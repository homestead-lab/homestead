"""Samba share inventory and in-place administration.

Share metadata is stored in a ConfigMap, while credentials live in a Secret.
The public inventory deliberately exposes only whether a password exists.  The
legacy deployment/ConfigMap formats are read so existing installations migrate
without losing access the next time a share is changed.
"""
import homestead_specs as SPECS
import base64
import homestead_kube as KUBE
import homestead_names as NAMES
import homestead_share_logins as LOGINS
import homestead_share_recycle as RECYCLE
import homestead_smb_recovery as RECOVERY
import homestead_storage_resize as RESIZE
import copy
import hashlib
import json
import os
import re
import threading
import time
import urllib.error


kget = ksend = create_pvc = None
# Bound by the server: puts Samba in place when the first share needs it.
install = None
NAMESPACE = "lab"
CACHE = {}
SAMBA_NAME = NAMES.object_name("smb")
LEGACY_NAME = "samba"
LOCK = threading.RLock()


def serialized(fn):
    def run(*args, **kwargs):
        with LOCK:
            return fn(*args, **kwargs)
    return run
def CONFIGMAP():
    """Where share definitions live."""
    return NAMES.object_name("shares", NAMESPACE)


def SECRET():
    """The passwords for those shares."""
    return NAMES.object_name("share-credentials", NAMESPACE, kind="secrets")


def LOGIN_SECRET():
    """Those passwords as the SMB server reads them (homestead_share_logins)."""
    return NAMES.object_name("share-logins", NAMESPACE, kind="secrets")


LONGHORN_NAMESPACE = "longhorn-system"
# A Samba rollout is a container restart, not a download: if the pod is not
# serving within this long, its mounts are not going to succeed.
ROLLOUT_TIMEOUT = 45
# How long a container may take to start (its startupProbe).
START_SECONDS = 300
# A background change that did not start, and when the server from before was put
# back. The same change waits RETRY_SECONDS before it interrupts shares that are
# served, and START_SECONDS while the server from before may still be starting.
RETRY_SECONDS = 3600
NOT_STARTED = {}


def bind(_kget, _ksend, _create_pvc, namespace, cache):
    global kget, ksend, create_pvc, NAMESPACE, CACHE
    kget, ksend, create_pvc, NAMESPACE, CACHE = _kget, _ksend, _create_pvc, namespace, cache
    NAMES.bind(_kget)


def _name(value):
    value = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,28}[a-z0-9])?", value):
        raise ValueError("share name must be 2-30 lowercase letters, numbers or dashes")
    if len(value) < 2:
        raise ValueError("share name must be 2-30 lowercase letters, numbers or dashes")
    return value


def _user(value):
    value = str(value or "lab").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", value):
        raise ValueError("username must be 1-32 letters, numbers, dots, dashes or underscores")
    return value


def _sub_path(value):
    """A folder inside the volume, kept relative and inside the claim."""
    value = str(value or "").strip().strip("/")
    if not value:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", value) or ".." in value.split("/"):
        raise ValueError("folder must be a relative path inside the volume, "
                         "such as media/photos")
    return value


def _claim_name(value):
    value = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", value):
        raise ValueError("volume name must use lowercase letters, numbers and dashes")
    return value


def _size(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError("share size must be a whole number of GB")
    if value < 1 or value > 65536:
        raise ValueError("share size must be between 1 and 65536 GiB")
    return value


def _not_found(error):
    return isinstance(error, urllib.error.HTTPError) and error.code == 404


def _quantity_gb(value):
    """Return a Kubernetes storage quantity in binary GiB."""
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([KMGTPE]i?|)", str(value or "").strip())
    if not match:
        return 0
    number, suffix = float(match.group(1)), match.group(2)
    binary = {"Ki": 1, "Mi": 2, "Gi": 3, "Ti": 4, "Pi": 5, "Ei": 6}
    decimal = {"K": 1, "M": 2, "G": 3, "T": 4, "P": 5, "E": 6}
    if suffix in binary:
        amount = number * (1024 ** binary[suffix])
    elif suffix in decimal:
        amount = number * (1000 ** decimal[suffix])
    else:
        amount = number
    gib = amount / (1024 ** 3)
    return int(round(gib)) if abs(gib - round(gib)) < 0.001 else round(gib, 2)


def _deployment_state():
    """Read legacy share definitions only when there is no saved inventory."""
    dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{SAMBA_NAME}", read=kget)
    if not dep:
        dep = KUBE.get_optional(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{LEGACY_NAME}", read=kget)
    if not dep:
        return [], {}, None
    spec = ((dep.get("spec") or {}).get("template") or {}).get("spec") or {}
    containers = spec.get("containers") or []
    if not containers:
        return [], {}, dep
    container = next((row for row in containers if row.get("name") in (SAMBA_NAME, LEGACY_NAME)), containers[0])
    claim_by_path = {}
    volumes = {row.get("name"): row for row in spec.get("volumes", []) or []}
    for mount in container.get("volumeMounts", []) or []:
        claim = (volumes.get(mount.get("name")) or {}).get("persistentVolumeClaim") or {}
        if claim.get("claimName"):
            claim_by_path[mount.get("mountPath", "")] = claim["claimName"]
    args = container.get("args", []) or []
    users, rows = LOGINS.in_arguments(args), []
    for index, arg in enumerate(args):
        if arg != "-s" or index + 1 >= len(args):
            continue
        parts = args[index + 1].split(";")
        if len(parts) < 2:
            continue
        name, path = parts[0], parts[1]
        pvc = claim_by_path.get(path, "")
        if not pvc:
            continue
        rows.append({
            "name": name, "pvc": pvc, "path": path, "size_gb": 0,
            "user": parts[5] if len(parts) > 5 and parts[5] else "lab",
            "public": (parts[4] if len(parts) > 4 else "no").lower() == "yes",
            "read_only": (parts[3] if len(parts) > 3 else "no").lower() == "yes",
            "created": "existing",
        })
    return rows, users, dep


def _config_rows():
    obj = KUBE.get_optional(f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP()}", read=kget)
    if not obj:
        return [], None
    try:
        rows = json.loads((obj.get("data") or {}).get("shares.json", "[]"))
    except (TypeError, ValueError) as error:
        raise ValueError("the saved share settings are invalid, so Samba was not changed") from error
    if not isinstance(rows, list):
        raise ValueError("the saved share settings are not a list, so Samba was not changed")
    return rows, obj


def _saved_credentials(obj):
    """The saved passwords in this Secret, None when they cannot be read."""
    try:
        raw = base64.b64decode((obj.get("data") or {}).get("credentials.json", "e30="))
        return json.loads(raw.decode())
    except (TypeError, ValueError):
        return None


def _credentials(tolerant=False):
    obj = KUBE.get_optional(f"/api/v1/namespaces/{NAMESPACE}/secrets/{SECRET()}", read=kget)
    if not obj:
        return {}, None
    value = _saved_credentials(obj)
    if not isinstance(value, dict):
        if tolerant:
            return {}, obj
        # Taken as "no passwords", the next save would write every share's
        # password away, and Samba would be set up without them (#621).
        raise ValueError("the saved share passwords could not be read, so nothing was changed")
    return value, obj


def _state(tolerant=False):
    """The shares, their passwords, and the objects they were read from.
    tolerant is for lists that only show them: passwords that cannot be read
    are then shown as none, where anything that saves or applies stops."""
    configured, config_obj = _config_rows()
    discovered, deployment_users, deployment = _deployment_state()
    credentials, secret_obj = _credentials(tolerant)
    # Once Homestead has saved a ConfigMap it is authoritative, including an
    # empty list. Merging old deployment arguments back in resurrected a share
    # after deletion and made the next create produce duplicate mount paths.
    rows = [dict(row) for row in (configured if config_obj is not None else discovered)
            if isinstance(row, dict)]
    for row in rows:
        name = str(row.get("name") or "")
        user = str(row.get("user") or "lab")
        legacy = row.pop("password", None)
        if row.get("public"):
            credentials.pop(name, None)
        elif legacy and name not in credentials:
            credentials[name] = {"user": user, "password": str(legacy)}
        if not row.get("public") and name not in credentials and deployment_users.get(user):
            credentials[name] = {"user": user, "password": deployment_users[user]}
        if not row.get("public") and name not in credentials:
            # Share settings and passwords saved at different moments: the
            # account has one password, whichever entry holds it.
            account = credentials.get("user:" + user) or next(
                (value for value in credentials.values() if value.get("user") == user and value.get("password")), None)
            if account:
                credentials[name] = dict(account)
        row["read_only"] = bool(row.get("read_only", False))
    # Account entries survive removal of the last share. The colon cannot
    # occur in a share name, so these keys coexist with legacy share entries.
    for value in list(credentials.values()):
        if value.get("password"):
            user = _user(value.get("user"))
            credentials.setdefault("user:" + user, dict(value))
    return rows, credentials, config_obj, secret_obj, deployment


def _pvc(name):
    return kget(f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/{name}")


def _pvc_size(obj):
    spec = (((obj.get("spec") or {}).get("resources") or {}).get("requests") or {}).get("storage")
    status = ((obj.get("status") or {}).get("capacity") or {}).get("storage")
    return _quantity_gb(status or spec), _quantity_gb(spec)


def _public(row, credentials, pvc=None):
    clean = {key: value for key, value in row.items()
             if key not in ("password", "has_password")}
    if pvc:
        clean["access_modes"] = list(((pvc.get("spec") or {}).get("accessModes") or []))
        actual, requested = _pvc_size(pvc)
        clean["size_gb"] = requested or clean.get("size_gb", 0)
        clean["actual_size_gb"] = actual or clean["size_gb"]
        clean["pvc_status"] = (pvc.get("status") or {}).get("phase", "")
    clean["has_password"] = bool((credentials.get(row.get("name")) or {}).get("password"))
    clean["read_only"] = bool(clean.get("read_only", False))
    clean["recycle"], clean["recycle_days"] = RECYCLE.setting(row)
    return clean


def list_shares():
    rows, credentials, _, _, _ = _state(tolerant=True)
    out = []
    for row in rows:
        try:
            pvc = _pvc(row.get("pvc", "")) if row.get("pvc") else None
        except Exception:
            pvc = None
        out.append(_public(row, credentials, pvc))
    return sorted(out, key=lambda row: row.get("name", ""))


CHANGED = ("The share settings were changed elsewhere meanwhile (another tab or another copy of "
           "Homestead), so this change was not saved over them. Open them again and try again.")


def _save(kind, plural, name, key, value, current):
    """Save one key of the ConfigMap or Secret read as current, keeping its
    labels, annotations and other keys. The write names the version read, so
    a save made meanwhile is refused (409) rather than undone (#621); that is
    said in words, and nothing is saved over it."""
    if current:
        body = copy.deepcopy(current)
        body["metadata"].pop("managedFields", None)
        body["data"] = {**(body.get("data") or {}), key: value}
        method, path = "PUT", f"/api/v1/namespaces/{NAMESPACE}/{plural}/{name}"
    else:
        body = {"apiVersion": "v1", "kind": kind, "metadata": {"name": name, "namespace": NAMESPACE},
                "data": {key: value}}
        if kind == "Secret":
            body["type"] = "Opaque"
        method, path = "POST", f"/api/v1/namespaces/{NAMESPACE}/{plural}"
    try:
        return ksend(method, path, body)
    except urllib.error.HTTPError as error:
        # 409: saved, or made, meanwhile. 404 on the update: deleted meanwhile.
        if error.code != 409 and not (error.code == 404 and current):
            raise
        error.close()
        raise ValueError(CHANGED) from None


def _save_config(rows, current=None):
    clean = [{key: value for key, value in row.items()
              if key not in ("password", "has_password", "actual_size_gb", "pvc_status")}
             for row in rows]
    return _save("ConfigMap", "configmaps", CONFIGMAP(), "shares.json", json.dumps(clean, indent=2), current)


def _clean_credentials(credentials):
    clean = {name: {"user": str(value.get("user") or "lab"),
                    "password": str(value.get("password") or ""),
                    **{flag: True for flag in ("typed", "kept") if value.get(flag)}}
             for name, value in credentials.items() if value.get("password")}
    for name, value in list(clean.items()):
        if not name.startswith("user:"):
            clean["user:" + value["user"]] = dict(value)
    return clean


def _save_credentials(credentials, current=None):
    return _save("Secret", "secrets", SECRET(), "credentials.json",
                 base64.b64encode(json.dumps(_clean_credentials(credentials), separators=(",", ":")).encode()).decode(),
                 current)


def _accounts(rows, credentials):
    """(the password of each user a private share names, the users whose
    password was typed in since the server reads its logins from the Secret,
    the users whose escaped text is kept as the login it meant before)."""
    users = _validate_access(rows, credentials)
    typed = {value.get("user") for value in credentials.values() if value.get("typed")}
    kept = {value.get("user") for value in credentials.values()
            if value.get("kept") and users.get(value.get("user")) == value.get("password")}
    return users, typed, kept - typed


def login_keys(deployment, rows, credentials, read=None):
    """The key of each user's login for this Deployment, "" for a login that
    has to be written first. Reads only."""
    users, typed, kept = _accounts(rows, credentials)
    if not users:
        return {}
    secret = KUBE.get_optional(f"/api/v1/namespaces/{NAMESPACE}/secrets/{LOGIN_SECRET()}", read=read or kget)
    found, new = LOGINS.keys(deployment, users, typed, secret, kept)
    return {user: "" if key in new else key for user, key in found.items()}


def save_logins(deployment, rows, credentials):
    """login_keys(), with the missing logins written. Only adds to the Secret,
    so two copies of Homestead can both write it and a change that is put back
    has nothing to put back here."""
    users, typed, kept = _accounts(rows, credentials)
    if not users:
        return {}
    path = f"/api/v1/namespaces/{NAMESPACE}/secrets/{LOGIN_SECRET()}"
    for _ in range(5):
        secret = KUBE.get_optional(path, read=kget)
        found, new = LOGINS.keys(deployment, users, typed, secret, kept)
        if not new:
            return found
        try:
            if secret is None:
                ksend("POST", path.rsplit("/", 1)[0], {
                    "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                    "metadata": {"name": LOGIN_SECRET(), "namespace": NAMESPACE}, "data": new})
            else:
                secret["data"] = {**(secret.get("data") or {}), **new}
                ksend("PUT", path, secret)
            return found
        except urllib.error.HTTPError as error:
            if error.code != 409:
                raise
            error.close()   # written meanwhile: look again
    raise ValueError(CHANGED)


def _tidy_logins(deployment, rows, credentials, saved_obj):
    """Take earlier logins out of the Secret (LOGINS.unused says when), and
    save what the saved passwords lack: a kept login's note, and an entry for
    each private share. Left for the next check when it cannot be done now.
    saved_obj is the passwords Secret credentials were read from: a save made
    since then is refused rather than undone."""
    try:
        users, typed, _ = _accounts(rows, credentials)
        texts = {value.get("user"): account_password(credentials, value.get("user")) for value in credentials.values()}
        texts.update(users)
        path = f"/api/v1/namespaces/{NAMESPACE}/secrets/{LOGIN_SECRET()}"
        secret = KUBE.get_optional(path, read=kget)
        unused = LOGINS.unused(deployment, texts, typed, secret, _samba_ready(), time.time())
        if unused:
            for name in unused:
                del secret["data"][name]
            ksend("PUT", path, secret)
        for user in LOGINS.noted(users, typed, secret):
            for value in credentials.values():
                if value.get("user") == user and value.get("password") == users[user]:
                    value["kept"] = True
        if saved_obj is not None and _clean_credentials(credentials) != _saved_credentials(saved_obj):
            _save_credentials(credentials, saved_obj)
    except Exception as error:
        print(f"network shares: the SMB logins were not tidied yet: {str(error)[:180]}", flush=True)


def _restore_object(path, previous, written):
    """Restore the exact pre-change object, including an absent object."""
    live = KUBE.get_optional(path, read=kget)
    written_version = ((written or {}).get("metadata") or {}).get("resourceVersion")
    live_version = ((live or {}).get("metadata") or {}).get("resourceVersion")
    if written_version and live_version != written_version:
        raise RuntimeError("share settings changed concurrently and were not overwritten")
    if previous is None:
        if live is not None:
            ksend("DELETE", path)
        return
    restored = copy.deepcopy(previous)
    if live is not None:
        version = (live.get("metadata") or {}).get("resourceVersion")
        if version:
            restored.setdefault("metadata", {})["resourceVersion"] = version
        ksend("PUT", path, restored)
    else:
        plural = path.rsplit("/", 1)[0]
        restored.setdefault("metadata", {}).pop("resourceVersion", None)
        ksend("POST", plural, restored)


def _commit(rows, credentials, config_obj, secret_obj, deployment):
    """Save settings and apply them as one user-visible share operation."""
    config_path = f"/api/v1/namespaces/{NAMESPACE}/configmaps/{CONFIGMAP()}"
    secret_path = f"/api/v1/namespaces/{NAMESPACE}/secrets/{SECRET()}"
    saved_config = saved_secret = None
    try:
        saved_secret = _save_credentials(credentials, secret_obj)
        saved_config = _save_config(rows, config_obj)
        return apply_samba(rows, credentials, deployment)
    except ChangedMeanwhile:
        # What is saved now includes the other change: putting this copy's
        # settings back would leave them out of step with the server.
        raise
    except Exception as error:
        # A Kubernetes 422 (or failed rollout) must not leave a phantom share
        # in the ConfigMap. The next request must see the same state as before.
        recovery = []
        for path, previous, written in ((config_path, config_obj, saved_config),
                                        (secret_path, secret_obj, saved_secret)):
            if written is None:
                continue
            try:
                _restore_object(path, previous, written)
            except Exception as failure:
                recovery.append(str(failure))
        if recovery:
            raise RuntimeError(f"{str(error).rstrip('.')}. The share settings could not be restored: "
                               + "; ".join(recovery)) from error
        raise


def account_password(credentials, user):
    """The password already in use by a Samba account, if it has one."""
    user = _user(user)
    saved = credentials.get("user:" + user) or {}
    if saved.get("password"):
        return str(saved["password"])
    for value in credentials.values():
        if value.get("user") == user and value.get("password"):
            return str(value["password"])
    return ""


def account_shares(rows, user, exclude=""):
    user = _user(user)
    return sorted(row["name"] for row in rows
                  if not row.get("public") and row.get("name") != exclude
                  and _user(row.get("user")) == user)


def _set_account_password(credentials, rows, user, password, typed=False):
    """Samba keeps one password per account, so set it everywhere that user appears.
    typed is for one a person has just given, which means exactly what it says
    (homestead_share_logins); otherwise the account's own is set again.

    Storing it per share is what allowed two shares to disagree about the same
    account, which then failed validation on every later change - including
    changes that had nothing to do with either share.
    """
    user = _user(user)
    password = str(password or "")
    if not password or any(c in password for c in (";", "\n", "\r", "\x00")):
        raise ValueError("password is required and cannot contain semicolons or line breaks")
    same = [value for value in credentials.values() if value.get("user") == user and value.get("password") == password]
    if typed:
        flags = {"typed": True} if LOGINS.escaped(password) else {}
    else:
        flags = {flag: True for flag in ("typed", "kept") if any(value.get(flag) for value in same)}
    entry = {"user": user, "password": password, **flags}
    credentials["user:" + user] = dict(entry)
    for name, value in credentials.items():
        if value.get("user") == user:
            credentials[name] = dict(entry)
    for row in rows:
        if row.get("public") or _user(row.get("user")) != user:
            continue
        credentials[row["name"]] = dict(entry)


def list_users():
    """Only account names, password presence and share membership leave the Secret."""
    rows, credentials, _, _, _ = _state(tolerant=True)
    names = {_user(row.get("user")) for row in rows if not row.get("public")}
    names.update(_user(value.get("user")) for value in credentials.values())
    return [{"user": user, "has_password": bool(account_password(credentials, user)),
             "shares": account_shares(rows, user)} for user in sorted(names)]


@serialized
def save_user(user, password, action="create"):
    if not str(user or "").strip():
        raise ValueError("username is required")
    user = _user(user)
    rows, credentials, config_obj, secret_obj, deployment = _state()
    exists = bool(account_password(credentials, user)) or bool(account_shares(rows, user))
    if action not in ("create", "password"):
        raise ValueError("choose create or password")
    if action == "create" and exists:
        raise ValueError("This SMB user already exists. Select it, or change its password in SMB users.")
    if action == "password" and not exists:
        raise ValueError("This SMB user no longer exists. Refresh the user list.")
    _set_account_password(credentials, rows, user, password, typed=True)
    assigned = account_shares(rows, user)
    if assigned:
        _validate_access(rows, credentials)
        result = _commit(rows, credentials, config_obj, secret_obj, deployment)
    else:
        _save_credentials(credentials, secret_obj)
        result = None
    _clear_cache()
    return {"user": user, "shares": assigned, "deployment": result,
            "message": "SMB password updated for all assigned shares. Samba is restarting." if assigned
                       else "SMB user saved"}


@serialized
def delete_user(user):
    if not str(user or "").strip():
        raise ValueError("username is required")
    user = _user(user)
    rows, credentials, _, secret_obj, _ = _state()
    assigned = account_shares(rows, user)
    if assigned:
        raise ValueError("SMB user is still used by: " + ", ".join(assigned) + ". Reassign those shares first.")
    credentials = {key: value for key, value in credentials.items() if value.get("user") != user}
    _save_credentials(credentials, secret_obj)
    return {"user": user, "message": "Unused SMB user removed"}


def _validate_access(rows, credentials):
    users = {}
    for row in rows:
        if row.get("public"):
            continue
        name, user = row["name"], _user(row.get("user"))
        secret = credentials.get(name) or {}
        password = str(secret.get("password") or "")
        if not password:
            raise ValueError(f"private share {name} needs a password")
        if user in users and users[user] != password:
            raise ValueError(f"private shares using {user} must use the same password")
        users[user] = password
    return users


def _longhorn_volume(pvc):
    name = (pvc.get("spec") or {}).get("volumeName") or ""
    if not name:
        return None
    return KUBE.get_optional(
        f"/apis/longhorn.io/v1beta2/namespaces/{LONGHORN_NAMESPACE}/volumes/{name}", read=kget)


def _samba_node():
    for name in (SAMBA_NAME, LEGACY_NAME):
        pods = KUBE.get_optional(
            f"/api/v1/namespaces/{NAMESPACE}/pods?labelSelector=app%3D{name}", read=kget) or {}
        for pod in pods.get("items", []) or []:
            node = (pod.get("spec") or {}).get("nodeName")
            if node:
                return node
    return ""


def claim_warnings(pvc_name):
    """Check a claim before Samba is touched, and say what looks risky.

    An unbound claim is refused: there is nothing to mount.  The subtle case is
    a volume already attached on another node.  A migratable volume answers a
    second node by starting a live migration rather than attaching, and
    Longhorn will not filesystem-mount it while that is in flight; a
    ReadWriteOnce volume simply cannot attach twice.  Both are warnings rather
    than refusals — the rollout guard is what protects the working shares —
    but they name the node, because that is the fact that decides it.
    """
    pvc = _pvc(pvc_name)
    phase = ((pvc.get("status") or {}).get("phase") or "").strip()
    if phase != "Bound":
        raise ValueError(f"volume {pvc_name} is {phase.lower() or 'not bound'}, "
                         "so it cannot back a share yet")
    volume = _longhorn_volume(pvc) or {}
    spec, status = volume.get("spec") or {}, volume.get("status") or {}
    attached = status.get("currentNodeID", "")
    here = _samba_node()
    warnings = []
    if attached and here and attached != here:
        modes = (pvc.get("spec") or {}).get("accessModes") or []
        if spec.get("migratable"):
            warnings.append(
                f"{pvc_name} may not mount on {here}. It is attached on {attached} and its storage "
                "class is migratable, so Longhorn will try to live-migrate it instead of attaching "
                "it. That mount usually fails. If it does, this change is rolled back and the "
                "existing shares keep working.")
        elif "ReadWriteMany" not in modes:
            warnings.append(
                f"Samba on {here} cannot mount {pvc_name} while it is attached on {attached}. "
                "It is ReadWriteOnce. If the mount fails, this change is rolled back and the "
                "existing shares keep working.")
    if status.get("robustness") and status["robustness"] not in ("healthy", ""):
        warnings.append(f"{pvc_name} is {status['robustness']} in Longhorn. Repair its volume copies "
                        "before relying on this share.")
    return warnings


def _samba_ready():
    deployment = _deployment_state()[2]
    if not deployment:
        return False
    desired = int((deployment.get("spec") or {}).get("replicas", 1) or 0)
    if desired == 0:
        return True
    status = deployment.get("status") or {}
    generation = int((deployment.get("metadata") or {}).get("generation", 0) or 0)
    return (int(status.get("observedGeneration", 0) or 0) >= generation and
            int(status.get("readyReplicas", 0) or 0) >= desired and
            int(status.get("updatedReplicas", 0) or 0) >= desired)


def _samba_blocker():
    """Whatever Kubernetes last complained about, so the error names the cause."""
    events = KUBE.get_optional(f"/api/v1/namespaces/{NAMESPACE}/events", read=kget) or {}
    messages = [item.get("message", "") for item in events.get("items", []) or []
                if str((item.get("involvedObject") or {}).get("name", "")).startswith(
                    (SAMBA_NAME + "-", LEGACY_NAME + "-"))
                and item.get("type") == "Warning"]
    return messages[-1][:220] if messages else ""


def _volume_name(name):
    return "hs-" + hashlib.sha1(name.encode()).hexdigest()[:12]


def filesystem_identity():
    """The service identity, independent of SMB login accounts."""
    identity = {}
    for variable, setting, default in (("USERID", "SAMBA_UID", "100"),
                                       ("GROUPID", "SAMBA_GID", "101")):
        value = os.environ.get(setting, default)
        if not re.fullmatch(r"[0-9]+", value) or not 0 < int(value) < 4294967295:
            raise ValueError(f"{setting} must be a nonzero numeric filesystem ID")
        identity[variable] = str(int(value))
    return identity


def shared_group_init(mounts, gid):
    """Prepare writable share roots without changing owners or descendants."""
    return {"name": "homestead-share-group", "image": NAMES.HELPER_IMAGE,
            "imagePullPolicy": "IfNotPresent",
            "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}},
            "terminationMessagePath": "/dev/termination-log",
            "terminationMessagePolicy": "File",
            "command": ["sh", "-ec", '\n'.join(
                # Already-prepared exports need no privileged metadata writes.
                f'if [ "$(stat -c %g /shares/{i})" != "{int(gid)}" ]; then '
                f'chgrp {int(gid)} /shares/{i}; fi; '
                f'mode=$(stat -c %a /shares/{i}); '
                f'if [ "$((0$mode & 02070))" -ne "$((02070))" ]; then '
                f'chmod g+rws /shares/{i}; fi'
                for i in range(len(mounts)))],
            "securityContext": {"runAsUser": 0},
            "volumeMounts": [{**mount, "mountPath": f"/shares/{i}"}
                             for i, mount in enumerate(mounts)]}


def configured_deployment(deployment, rows, credentials, logins=None):
    """Build the whole dedicated SMB pod from the authoritative share list.
    logins are the users' keys (save_logins); left out, the Deployment's own."""
    users = _validate_access(rows, credentials)
    deployment = copy.deepcopy(deployment)
    suspended = RECOVERY.read(deployment).get("suspended", {})
    spec = deployment["spec"]["template"]["spec"]
    logins = LOGINS.named(deployment) if logins is None else logins
    deployment["spec"]["strategy"] = {"type": "Recreate"}
    # Homestead goes back by writing the Deployment from before (_guard_rollout),
    # so this one needs no earlier ReplicaSets and no copy of "kubectl apply".
    deployment["spec"]["revisionHistoryLimit"] = 0
    (deployment["metadata"].get("annotations") or {}).pop(LOGINS.LAST_APPLIED, None)
    container = next((row for row in spec["containers"] if row.get("name") in (SAMBA_NAME, LEGACY_NAME)),
                     spec["containers"][0])
    # A shared group allows apps to retain their own UIDs and private appdata.
    identity = filesystem_identity()
    login_args, login_env = LOGINS.server(users, logins, LOGIN_SECRET())
    container["env"] = [row for row in container.get("env", [])
                        if row.get("name") not in {*identity, "PERMISSIONS"}
                        and not str(row.get("name")).startswith(LOGINS.ENV)] + login_env + [
                            {"name": name, "value": value} for name, value in identity.items()] + [
                                {"name": "PERMISSIONS", "value": ""}]
    # An explicit empty value also overrides image defaults and envFrom.
    # Include API-defaulted nonzero values so reconciliation is idempotent.
    container["startupProbe"] = {"tcpSocket": {"port": 445}, "periodSeconds": 5, "timeoutSeconds": 1,
                                 "successThreshold": 1, "failureThreshold": START_SECONDS // 5}
    container["readinessProbe"] = {"tcpSocket": {"port": 445}, "periodSeconds": 5, "timeoutSeconds": 2,
                                   "successThreshold": 1, "failureThreshold": 2}
    # This is a dedicated Homestead workload. Every mount and share argument
    # comes from the share inventory; a hand-edited mount must not survive or
    # collide with the one Homestead generates for the same path.
    mounts, volumes = [], []
    # The image's -p recursively chowns/chmods all shares, including appdata.
    # Shared-group preparation only changes writable mount roots.
    args = []
    attached, paths, share_mounts = {}, set(), {}
    for row in sorted(rows, key=lambda item: item["name"]):
        if not row.get("pvc") or row["pvc"] in suspended:
            continue
        path = row.get("path") or f"/shares/{row['name']}"
        if path in paths:
            raise ValueError(f"two shares cannot mount at {path}")
        paths.add(path)
        # Two shares can live in different folders of one claim, so the volume
        # is keyed by claim and the folder becomes the mount's subPath.
        volume_name = attached.get(row["pvc"]) or _volume_name("claim:" + row["pvc"])
        readonly = bool(row.get("read_only", False))
        mount = {"name": volume_name, "mountPath": path}
        if readonly:
            mount["readOnly"] = True
        if row.get("sub_path"):
            mount["subPath"] = row["sub_path"]
        mounts.append(mount)
        if row["pvc"] not in attached:
            attached[row["pvc"]] = volume_name
            volumes.append({"name": volume_name,
                            "persistentVolumeClaim": {"claimName": row["pvc"]}})
        # A guest share names no users: the image turns a name here into
        # "valid users", which shut guests out of a share marked for them.
        args += ["-s", f"{row['name']};{path};yes;{'yes' if readonly else 'no'};"
                       f"{'yes' if row.get('public') else 'no'};{'all' if row.get('public') else _user(row.get('user'))}"]
        args += RECYCLE.share_args(row)
        share_mounts[row["name"]] = mount
    # The image's own recycle bin is on every share and never emptied: off,
    # first, and each share given its own as its settings say.
    args = ["-r"] + args
    args += login_args
    args += ["-g", "server min protocol = SMB2",
             "-g", "force group = smb",
             "-g", "create mask = 0664", "-g", "force create mode = 0660",
             "-g", "directory mask = 2775", "-g", "force directory mode = 2770"]
    writable = [mount for mount in mounts if not mount.get("readOnly")]
    written = next((item for item in spec.get("initContainers", [])
                    if item.get("name") == "homestead-share-group"), None)
    init = [item for item in spec.get("initContainers", [])
            if item.get("name") != "homestead-share-group"]
    if writable:
        init.append(SPECS.kept_image(written, shared_group_init(writable, identity["GROUPID"])))
    if init:
        spec["initContainers"] = init
    else:
        spec.pop("initContainers", None)
    container["args"], container["volumeMounts"], spec["volumes"] = args, mounts, volumes
    RECYCLE.place_cleaner(spec, container.get("name"), rows, share_mounts)
    return deployment


@serialized
def apply_samba(rows, credentials, deployment=None):
    deployment = deployment or _deployment_state()[2]
    if not deployment and install:
        # The first share brings SMB with it rather than asking for it.
        deployment = install()
    if not deployment:
        raise ValueError("the SMB deployment is not installed")
    if deployment["metadata"]["name"] == LEGACY_NAME and install:
        # The installer adopts and renames a legacy deployment using the
        # ConfigMap that _commit just saved. Its creation is already a rollout.
        return install()
    name = deployment["metadata"]["name"]
    previous, was_serving = copy.deepcopy(deployment), _samba_ready()
    deployment = configured_deployment(deployment, rows, credentials, save_logins(deployment, rows, credentials))
    deployment["spec"]["template"].setdefault("metadata", {}).setdefault(
        "annotations", {})[NAMES.key("share-update-at")] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result = ksend("PUT", f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{name}", deployment)
    _guard_rollout(previous, was_serving, name, _template(result) or _template(deployment))
    return result


@serialized
def reconcile_samba(image="", retry_recovery=False):
    """Repair drift without restarting a pod whose share spec already matches."""
    rows, credentials, config_obj, secret_obj, deployment = _state()
    if not deployment or deployment["metadata"]["name"] != SAMBA_NAME:
        return {"state": "absent" if not deployment else "legacy"}
    if config_obj is None:
        _save_config(rows)
        _save_credentials(credentials, secret_obj)
    previous_recovery = RECOVERY.read(deployment)
    if retry_recovery:
        previous_recovery = {**previous_recovery, "restore_failures": {}, "pending": {}}
    observed, warning = RECOVERY.observe(rows, kget, NAMESPACE)
    recovery = RECOVERY.plan(previous_recovery, rows, observed, warning, time.time())
    planned = copy.deepcopy(deployment)
    RECOVERY.write(planned, recovery)
    logins = login_keys(planned, rows, credentials)
    desired = configured_deployment(planned, rows, credentials, logins)
    actual_spec = deployment["spec"]["template"]["spec"]
    desired_spec = desired["spec"]["template"]["spec"]
    actual_container = actual_spec["containers"][0]
    desired_container = desired_spec["containers"][0]
    if image:
        desired_container["image"] = image
    fields = ("args", "env", "volumeMounts", "image", "startupProbe", "readinessProbe")
    # Compared without the zero values Kubernetes leaves out when it stores
    # a spec, or every check finds drift and restarts SMB (homestead_specs).
    changed = any(not SPECS.same(actual_container.get(field), desired_container.get(field)) for field in fields)
    changed |= not SPECS.same(actual_spec.get("volumes", []), desired_spec.get("volumes", []))
    changed |= not SPECS.same(actual_spec.get("initContainers", []), desired_spec.get("initContainers", []))
    changed |= not SPECS.same(deployment["spec"].get("strategy"), desired["spec"].get("strategy"))
    if not changed:
        NOT_STARTED.clear()
        _tidy_logins(deployment, rows, credentials, secret_obj)
        if (RECOVERY.read(deployment) != recovery or deployment["spec"].get("revisionHistoryLimit") != 0
                or LOGINS.LAST_APPLIED in (deployment["metadata"].get("annotations") or {})):
            # Nothing in the pod: this must not restart SMB.
            ksend("PUT", f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{SAMBA_NAME}", desired)
        return {"state": "current", "shares": len(rows)}
    previous, was_serving = copy.deepcopy(deployment), _samba_ready()
    # With the passwords and not the names of their logins, which are new each time.
    wanted = hashlib.sha256(json.dumps([desired_spec, _accounts(rows, credentials)[0]],
                                       sort_keys=True).encode()).hexdigest()
    if not retry_recovery and NOT_STARTED.get("wanted") == wanted and time.time() < NOT_STARTED["at"] + (
            RETRY_SECONDS if was_serving else START_SECONDS):
        _tidy_logins(deployment, rows, credentials, secret_obj)
        if RECOVERY.read(deployment) != recovery:
            # Volumes that stop or start answering are counted meanwhile; the pod stays as it is.
            noted = copy.deepcopy(deployment)
            RECOVERY.write(noted, recovery)
            ksend("PUT", f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{SAMBA_NAME}", noted)
        raise ValueError("The SMB server could not start with its new settings, so the previous server is kept. "
                         "Homestead tries again in an hour at most. To try now, choose Repair SMB server.")
    if "" in logins.values():
        LOGINS.point(desired_container, save_logins(planned, rows, credentials))
    desired["spec"]["template"].setdefault("metadata", {}).setdefault(
        "annotations", {})[NAMES.key("share-update-at")] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    restored = set(previous_recovery.get("suspended", {})) - set(recovery["suspended"])
    if restored:
        # If a seemingly recovered mount still cannot start, roll back to the
        # working subset and stop retrying it every minute (disconnect storm).
        rollback = copy.deepcopy(previous_recovery)
        for claim in restored:
            rollback.setdefault("pending", {}).pop(claim, None)
            rollback.setdefault("restore_failures", {})[claim] = "The recovered volume could not start SMB. Check its mounts, then retry recovery."
        RECOVERY.write(previous, rollback)
    written = ksend("PUT", f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{SAMBA_NAME}", desired)
    try:
        _guard_rollout(previous, was_serving, SAMBA_NAME, _template(written) or _template(desired))
    except ChangedMeanwhile:
        raise   # nothing was put back, so nothing is held: the next check starts from what runs now
    except ValueError:
        NOT_STARTED.update(wanted=wanted, at=time.time())
        raise
    return {"state": "repaired", "shares": len(rows)}


class ChangedMeanwhile(ValueError):
    """The shares were changed elsewhere while a change waited to start."""


def _template(obj):
    """The pod template of a Deployment as written, or None."""
    return ((obj.get("spec") or {}).get("template")) if isinstance(obj, dict) else None


def _not_put_back(why, blocker):
    """The refusal, cause first, way out, then what Kubernetes said."""
    said = blocker.rstrip(". ")
    return ("Samba could not start with this change. " + why + ", so the previous shares were not put back. "
            "Open the shares again and check them." + (f" Kubernetes said: {said}." if said else ""))


def _guard_rollout(previous, was_serving, name, written):
    """Put the old shares back if the new spec cannot start.

    Samba uses the Recreate strategy because its claims are mostly
    ReadWriteOnce, so the serving pod is gone before the replacement mounts
    anything. A share that cannot be mounted would therefore take every
    working share down with it. If Samba was serving before the change, it has
    to be serving after it — otherwise the change is reverted and refused.

    written is the pod template this change wrote. Another copy of Homestead
    can change the SMB server while this one waits, and the put-back must not
    undo that: it goes ahead only while the template is still the one written
    (a Deployment removed meanwhile is a change too). Not
    the generation or the resourceVersion: an annotation write (the leader's
    recovery note) moves both and changes no share.
    """
    if not was_serving:
        return ""
    deadline = time.time() + ROLLOUT_TIMEOUT
    while time.time() < deadline:
        if _samba_ready():
            return ""
        time.sleep(1.5)
    blocker = _samba_blocker()
    path = f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{name}"
    if previous:
        # Twice: a status write by the controller between the read and the
        # put-back can move the resourceVersion (409) and changes no share.
        for _ in range(2):
            live = KUBE.get_optional(path, read=kget)
            if live is None or _template(live) != written:
                raise ChangedMeanwhile(_not_put_back("The SMB server was changed elsewhere meanwhile", blocker))
            restored = copy.deepcopy(previous)
            restored["metadata"]["resourceVersion"] = live["metadata"].get("resourceVersion", "")
            try:
                ksend("PUT", path, restored)
                break
            except urllib.error.HTTPError as error:
                if error.code != 409:
                    raise
                error.close()
        else:
            raise ChangedMeanwhile(_not_put_back("The SMB server kept being updated", blocker))
    raise ValueError("Samba could not start with this change, so the previous shares were "
                     "restored" + (f": {blocker}" if blocker else "."))


def _clear_cache():
    for key in list(CACHE):
        if key.startswith(("vol", "stor", "flow", "work", "wl", "node")):
            CACHE.pop(key, None)


@serialized
def create_share(name, size_gb, user, password, public, read_only=False,
                 pvc=None, sub_path="", storage_class=None, access_mode=None, new_name="", samba_ip="", account_mode=None,
                 recycle=True, recycle_days=None):
    """Create a share on a new Longhorn claim, or on a folder of an existing one.
    pvc names a claim that exists; new_name the one to create, if not share-<name>."""
    name, user, sub_path = _name(name), _user(user), _sub_path(sub_path)
    recycle_days = RECYCLE.days_value(recycle_days)
    rows, credentials, config_obj, secret_obj, deployment = _state()
    if any(row.get("name") == name for row in rows):
        raise ValueError("This share already exists. Use Edit to change it.")
    if account_mode not in (None, "existing", "new"):
        raise ValueError("choose an existing or new SMB user")
    if not public and account_mode:
        known = bool(account_password(credentials, user))
        if account_mode == "existing" and (not known or password):
            raise ValueError("Select an existing SMB user. Change passwords in SMB users.")
        if account_mode == "new" and known:
            raise ValueError("This SMB user already exists. Select it from the existing users.")
        if account_mode == "new" and (not password or any(c in str(password) for c in (";", "\n", "\r", "\x00"))):
            raise ValueError("password is required and cannot contain semicolons or line breaks")
    if not deployment and install:
        # Samba first: if it cannot be put in place - no address to give it,
        # say - nothing of the share has been made yet to leave behind.
        deployment = install(samba_ip)
    password, reused = str(password or ""), False
    if not public and not password:
        password = account_password(credentials, user)
        reused = bool(password)
        if not password:
            raise ValueError("a password is required for a private share")
    reuse = bool(pvc)
    pvc_name = _claim_name(pvc) if reuse else _claim_name(new_name or f"share-{name}")
    warnings = []
    if reuse:
        warnings = claim_warnings(pvc_name)
        # Borrowed claims keep their own size; Homestead only mounts them.
        try:
            size_gb = _pvc_size(_pvc(pvc_name))[1] or 0
        except Exception as error:
            if _not_found(error):
                raise ValueError(f"volume {pvc_name} does not exist in {NAMESPACE}")
            raise
    else:
        size_gb = _size(size_gb)
        try:
            create_pvc(NAMESPACE, pvc_name, size_gb, storage_class,
                       access_mode or "ReadWriteOnce")
        except urllib.error.HTTPError as error:
            if error.code == 409:
                raise ValueError(f"PVC {pvc_name} already exists and was not changed")
            raise
    row = {"name": name, "pvc": pvc_name, "path": f"/shares/{name}",
           "sub_path": sub_path, "owned": not reuse,
           "size_gb": size_gb, "user": user, "public": bool(public),
           "read_only": bool(read_only), "recycle": recycle is not False, "recycle_days": recycle_days,
           "created": time.strftime("%Y-%m-%d %H:%M")}
    rows.append(row)
    if not public:
        _set_account_password(credentials, rows, user, password, typed=not reused)
        if not reused:
            shared_with = account_shares(rows, user, exclude=name)
            if shared_with:
                warnings.append(f"{user} is also used by {', '.join(shared_with)}. Samba keeps one "
                                "password per account, so those shares now use this password too.")
    _validate_access(rows, credentials)
    try:
        result = _commit(rows, credentials, config_obj, secret_obj, deployment)
    except Exception:
        if not reuse:
            # The volume made for this share is empty: gone with it, so trying
            # again is not refused with "already exists".
            try:
                ksend("DELETE", f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/{pvc_name}")
            except Exception:
                pass
        raise
    _clear_cache()
    return {"shares": [_public(item, credentials) for item in rows], "warnings": warnings,
            "deployment": result,
            "message": f"Share {name} created" + (f" using the existing {user} password" if reused else "")}


@serialized
def edit_share(name, size_gb, user, password, public, read_only=False, recycle=None, recycle_days=None):
    """recycle and recycle_days left as None keep the share's recycle bin as it is."""
    name, user = _name(name), _user(user)
    rows, credentials, config_obj, secret_obj, deployment = _state()
    row = next((item for item in rows if item.get("name") == name), None)
    if not row:
        raise ValueError("share not found")
    pvc = _pvc(row.get("pvc", ""))
    _, old_size = _pvc_size(pvc)
    owned = row.get("owned", True)
    if not owned:
        # The claim belongs to another workload; resize it from Volumes instead.
        size_gb = old_size or row.get("size_gb", 0)
    else:
        size_gb = _size(size_gb)
        if old_size and size_gb < old_size:
            raise ValueError(f"Longhorn volumes cannot shrink. Choose at least {old_size} GiB.")
        if not old_size or size_gb > old_size:
            RESIZE.require(pvc, kget)
    previous = (bool(row.get("public")), str(row.get("user") or "lab"),
                bool(row.get("read_only", False)), RECYCLE.setting(row))
    bin_on, bin_days = RECYCLE.setting(row)
    if recycle is not None:
        bin_on = bool(recycle)
    if recycle_days is not None:
        bin_days = RECYCLE.days_value(recycle_days)
    row.update(size_gb=size_gb, user=user, public=bool(public),
               read_only=bool(read_only), recycle=bin_on, recycle_days=bin_days)
    password_changed = bool(password)
    if public:
        password_changed = password_changed or name in credentials
        credentials.pop(name, None)
    elif password:
        _set_account_password(credentials, rows, user, password, typed=True)
    else:
        existing = account_password(credentials, user) or account_password(credentials, previous[1])
        if not existing:
            raise ValueError(f"{user} has no password yet. Set one to keep this share private.")
        _set_account_password(credentials, rows, user, existing)
    access_changed = previous != (bool(public), user, bool(read_only), (bin_on, bin_days)) or password_changed
    _validate_access(rows, credentials)
    if owned and (not old_size or size_gb > old_size):
        pvc["spec"]["resources"]["requests"]["storage"] = f"{size_gb}Gi"
        ksend("PUT", f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/{row['pvc']}", pvc)
    if access_changed:
        result = _commit(rows, credentials, config_obj, secret_obj, deployment)
    else:
        _save_credentials(credentials, secret_obj)
        _save_config(rows, config_obj)
        result = None
    _clear_cache()
    return {"shares": [_public(item, credentials) for item in rows],
            "deployment": result, "deployment_updated": access_changed,
            "message": (f"Share {name} updated. Samba is restarting." if access_changed
                        else f"Share {name} size updated")}


@serialized
def delete_share(name):
    name = _name(name)
    rows, credentials, config_obj, secret_obj, deployment = _state()
    keep = [row for row in rows if row.get("name") != name]
    podspec = (((deployment or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    before_claims = {(v.get("persistentVolumeClaim") or {}).get("claimName") for v in podspec.get("volumes") or []}
    after_claims = {row.get("pvc") for row in keep}
    removed_claims = sorted(c for c in before_claims - after_claims if c)
    if len(keep) == len(rows):
        # A prior request may have saved its config while an old mount survived.
        # Repeating removal repairs drift without recreating a missing add-on.
        result = None
        if deployment:
            desired = configured_deployment(deployment, keep, credentials,
                                            login_keys(deployment, keep, credentials))["spec"]["template"]["spec"]
            if desired != podspec:
                result = apply_samba(keep, credentials, deployment)
        _clear_cache()
        return {"shares": [_public(item, credentials) for item in keep],
                "deployment": result, "removed_claims": removed_claims,
                "message": "The share had already been removed. The SMB settings were checked and corrected."}
    old_claim = next(row.get("pvc") for row in rows if row.get("name") == name)
    remaining = [row["name"] for row in keep if row.get("pvc") == old_claim]
    credentials.pop(name, None)
    result = _commit(keep, credentials, config_obj, secret_obj, deployment)
    _clear_cache()
    return {"shares": [_public(item, credentials) for item in keep],
            "deployment": result, "removed_claims": removed_claims, "remaining_shares": remaining,
            "message": f"Share {name} removed. Its volume was kept" +
                       (f" and remains mounted for {', '.join(remaining)}" if remaining else ". Waiting for the old SMB pod to release it.")}


def removal_progress(item):
    """Ready replicas alone do not prove that an old pod released its mounts."""
    ref = item["ref"]
    if time.time() - ref["since"] > 1200:
        return "failed", 50, "The SMB pod has not released its volumes after 20 minutes. Check the stopping pods and the health of the hosts. No volumes were deleted."
    deployment = _deployment_state()[2]
    if deployment and ref.get("uid") and deployment["metadata"].get("uid") != ref["uid"]:
        return "failed", 20, "The SMB deployment was replaced. Review its current shares."
    claims = set(ref.get("removed_claims") or [])
    spec = (((deployment or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    if any((v.get("persistentVolumeClaim") or {}).get("claimName") in claims for v in spec.get("volumes") or []):
        return "failed", 20, "The SMB settings refer to a removed volume again. Review the shares before trying again."
    pods = kget(f"/api/v1/namespaces/{NAMESPACE}/pods?labelSelector=app%3D{SAMBA_NAME}")
    if not isinstance(pods.get("items"), list) or pods.get("metadata", {}).get("continue"):
        raise ValueError("SMB pod inventory incomplete")
    holding = [p["metadata"]["name"] for p in pods["items"] if any(
        (v.get("persistentVolumeClaim") or {}).get("claimName") in claims for v in (p.get("spec") or {}).get("volumes") or [])]
    if holding:
        return "running", 45, "Waiting for old SMB pod mount release: " + ", ".join(holding)
    if deployment and not _samba_ready():
        return "running", 75, "The removed volumes are released. Waiting for the remaining SMB shares to be ready."
    _clear_cache()
    return "succeeded", 100, "Share settings removed, and the old pods released the volumes. The volumes and data are kept." if claims else "Share removed. Its volume stays mounted for the other shares."


# Its routes and who may use them (homestead_routes.py).
ROUTES = {
    ("GET", "/api/shares"): ("admin", lambda request: list_shares()),
    ("GET", "/api/shares/users"): ("admin", lambda request: list_users()),
    ("POST", "/api/shares/users/delete"): ("admin", lambda request: {"ok": True, **delete_user(request.body.get("user"))}),
}


def register(ops):
    """The job store's entry for removing a share (#622)."""
    ops.RESOLVERS["share-remove"] = removal_progress
