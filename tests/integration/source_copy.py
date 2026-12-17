"""Disposable, network-isolated real SSH/rsync rehearsal; no Kubernetes writes.

Run only in source-copy.Dockerfile with the repository mounted read-only,
--network none and no host ports/volumes other than that read-only repository.
All keys, credentials and source/destination files are generated inside the fixture.
"""
import copy
import hashlib
import os
from pathlib import Path
import secrets
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, "/repo/server")
import homestead_imports as imports
import homestead_container_import as CONTAINER_IMPORT
import homestead_storage_classes as STORAGE_CLASSES
import homestead_source_ssh as ssh
from unraid_vm_copy import exercise as exercise_vm_copy


def run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


with tempfile.TemporaryDirectory(prefix="source-copy-") as directory:
    root = Path(directory)
    keypath = root / "host_key"
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(keypath))
    public = " ".join(keypath.with_suffix(".pub").read_text().split()[:2])
    password = secrets.token_urlsafe(32)
    run("chpasswd", input="root:" + password + "\n")
    env = {**os.environ, "SSHPASS": password}
    config = root / "sshd_config"
    config.write_text(f"Port 2222\nListenAddress 127.0.0.1\nHostKey {keypath}\n"
                      "PasswordAuthentication yes\nPermitRootLogin yes\nUsePAM no\n"
                      "PidFile /tmp/fixture-sshd.pid\nLogLevel VERBOSE\n")
    daemon = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", str(config)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        src = {"name": "fixture", "host": "127.0.0.1", "user": "root", "port": 2222}
        src["ssh_trust"] = {**ssh.key(public), "connection": ssh.connection(src)}
        for attempt in range(50):
            scan = subprocess.run(["sh", "-c", ssh.scan_script(src)], capture_output=True, text=True)
            if scan.returncode == 0:
                break
            time.sleep(.1)
        assert ssh.candidate(scan.stdout.splitlines())["key"] == public
        run("sh", "-c", ssh.setup(src) + ssh.command(src, "printf verified"), env=env)
        exercise_vm_copy(src, env, root)

        other = root / "different_key"
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other))
        wrong = copy.deepcopy(src)
        wrong["ssh_trust"]["key"] = " ".join(other.with_suffix(".pub").read_text().split()[:2])
        marker = root / "must-not-execute"
        result = subprocess.run(["sh", "-c", ssh.setup(wrong) + ssh.command(wrong, f"touch {marker}")],
                                env=env, capture_output=True, text=True)
        assert result.returncode != 0 and not marker.exists(), "wrong key permitted a remote command"
        assert "Host key verification failed" in result.stderr or "REMOTE HOST IDENTIFICATION HAS CHANGED" in result.stderr
        print("PASS: unknown/changed key rejected; verified key connects", flush=True)

        # A discovered source must be the exact stopped container, not merely
        # another container with the same name. The SSH command itself is real.
        state = root / "docker-state"
        docker = Path("/usr/local/bin/docker")
        docker.write_text(f"#!/bin/sh\ncat {state}\n")
        docker.chmod(0o755)
        identity = "a" * 64
        source_dir = root / "source with spaces"
        source_dir.mkdir()
        (source_dir / "a-small").write_text("application configuration\n")
        (source_dir / "z-large").write_bytes(secrets.token_bytes(8 * 1024 * 1024))
        hashes = {p.name: digest(p) for p in source_dir.iterdir()}
        destination = Path("/appdata")
        destination.mkdir()
        (destination / "borrowed-file").write_text("preserve borrowed destination data")
        cfg = {"source": "fixture", "name": "fixture", "image": "example/app:1",
               "create_workload": False, "source_container_id": identity,
               "source_consistency": "stopped", "remote_path": str(source_dir),
               "pvc": "fixture-data", "size_gb": 1, "mount_path": "/config",
               "mappings": [{"remote_path": str(source_dir), "mount_path": "/config", "bytes": 9 * 1024 ** 2}]}
        # The fixture has no cluster: state the storage classes it assumes, as the unit tests do
        # (tests/fakes/storage_classes.py). The import names no class, so the one rule picks.
        classes = [{"name": "longhorn-r2", "provisioner": STORAGE_CLASSES.LONGHORN_PROVISIONER,
                    "default": False, "internal": False, "made_for": ""}]
        with mock.patch.object(imports, "_source", return_value=src), \
                mock.patch.object(STORAGE_CLASSES, "storage_classes", lambda: [dict(c) for c in classes]):
            prepared = CONTAINER_IMPORT.prepare_import(cfg)
        job = prepared["job"]
        assert job["spec"]["backoffLimit"] == 0
        assert job["spec"]["template"]["spec"]["restartPolicy"] == "Never"
        script = job["spec"]["template"]["spec"]["containers"][0]["command"][-1]
        script = script.replace("apk add --no-cache rsync openssh-client sshpass >/dev/null 2>&1", ":")
        for status in (identity + " true false false", "b" * 64 + " false false false"):
            state.write_text(status)
            result = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True)
            assert result.returncode != 0 and not (destination / "a-small").exists()
        print("PASS: running or replaced source refused before copying", flush=True)

        state.write_text(identity + " false false false")
        low_space = "df() { printf 'Filesystem blocks used available capacity mounted\\nfixture 100 100 0 100%% /\\n'; };\n"
        result = subprocess.run(["sh", "-c", low_space + script], env=env, capture_output=True, text=True)
        assert result.returncode != 0 and not (destination / "a-small").exists()
        assert "insufficient destination free space" in CONTAINER_IMPORT.import_progress(result.stdout)["error_detail"]
        assert (destination / "borrowed-file").exists()
        print("PASS: mounted destination free-space check refuses copy with an actionable error", flush=True)

        alias = destination / "alias"
        alias.symlink_to(source_dir, target_is_directory=True)
        result = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True)
        assert result.returncode != 0 and not (destination / "a-small").exists()
        assert "symbolic links" in result.stdout
        alias.unlink()
        print("PASS: unsafe destination link refuses copy without touching either side", flush=True)

        logpath = root / "interrupted.log"
        with logpath.open("w") as log:
            process = subprocess.Popen(["sh", "-c", script.replace("rsync -aH", "rsync --bwlimit=256 -aH")],
                                       env=env, stdout=log, stderr=log, start_new_session=True)
            try:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not (destination / "a-small").exists():
                    if process.poll() is not None:
                        raise AssertionError(logpath.read_text())
                    time.sleep(.1)
                assert (destination / "a-small").exists(), "copy never started"
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)
        assert process.returncode != 0 and "==> done" not in logpath.read_text()
        assert not (destination / "z-large").exists()
        assert (destination / "borrowed-file").read_text() == "preserve borrowed destination data"
        assert hashes == {p.name: digest(p) for p in source_dir.iterdir()}
        print("PASS: interrupted copy is unsuccessful; partial destination and original source preserved", flush=True)

        # Deliberately launch a fresh copy after inspecting partial data. The
        # product does not automatically replay an uncertain/failed Job.
        result = run("sh", "-c", script, env=env)
        assert "==> done" in result.stdout
        assert all(digest(destination / name) == value for name, value in hashes.items())
        assert (destination / "borrowed-file").exists()
        print("PASS: explicit fresh copy completes with matching hashes and preserves borrowed files", flush=True)

        result = subprocess.run(["sh", "-c", "sync() { return 1; };\n" + script], env=env, capture_output=True, text=True)
        assert result.returncode != 0 and "==> done" not in result.stdout
        assert hashes == {p.name: digest(p) for p in source_dir.iterdir()}
        print("PASS: failed final flush cannot emit a successful completion marker", flush=True)

        # Simulate a writer restarting after the initial check: successful file
        # transfer must not emit the workflow's final completion marker.
        counter = root / "checked"
        docker.write_text(f"#!/bin/sh\nif [ -e {counter} ]; then echo '{identity} true false false'; "
                          f"else touch {counter}; echo '{identity} false false false'; fi\n")
        result = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True)
        assert result.returncode != 0 and "==> done" not in result.stdout
        print("PASS: source restarting during copy prevents completion", flush=True)

        def real_probe(tag, script, src, **kwargs):
            return run("sh", "-c", ssh.setup(src) + script, env=env).stdout.splitlines()
        with mock.patch.object(imports, "_source", return_value=src), mock.patch.object(imports, "run_probe", side_effect=real_probe):
            measured = CONTAINER_IMPORT.measure_source_paths("fixture", [str(source_dir), str(root / "missing")])
            assert measured["paths"][0]["measured"] and not measured["paths"][1]["exists"]
            try:
                imports.browse_source("fixture", str(root / "missing"))
                raise AssertionError("failed browse returned empty success")
            except subprocess.CalledProcessError:
                pass
        print("PASS: missing measurement is explicit; failed browse is not empty success", flush=True)

        # A single file mounted into the container (#1702) is
        # copied as that file, and a source that is not what the import expected stops
        # the copy before anything is written.
        docker.write_text(f"#!/bin/sh\ncat {state}\n")
        state.write_text(identity + " false false false")
        single = root / "single.yml"
        single.write_text("only: this file\n")
        file_cfg = dict(cfg, mappings=[{"remote_path": str(source_dir), "mount_path": "/config"},
                                       {"remote_path": str(single), "mount_path": "/app/single.yml", "file": True}])
        with mock.patch.object(imports, "_source", return_value=src), \
                mock.patch.object(STORAGE_CLASSES, "storage_classes", lambda: [dict(c) for c in classes]):
            file_script = CONTAINER_IMPORT.prepare_import(file_cfg)["job"]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
            wrong_kind = dict(file_cfg, mappings=[{"remote_path": str(source_dir), "mount_path": "/config", "file": True}])
            wrong_script = CONTAINER_IMPORT.prepare_import(wrong_kind)["job"]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
        file_script = file_script.replace("apk add --no-cache rsync openssh-client sshpass >/dev/null 2>&1", ":")
        wrong_script = wrong_script.replace("apk add --no-cache rsync openssh-client sshpass >/dev/null 2>&1", ":")
        result = subprocess.run(["sh", "-c", file_script], env=env, capture_output=True, text=True)
        assert "==> done" in result.stdout, result.stdout + result.stderr
        copied_file = destination / "single.yml" / "single.yml"
        assert copied_file.is_file() and digest(copied_file) == digest(single), sorted(str(p) for p in destination.rglob("*"))
        print("PASS: a single-file mount is copied as that file", flush=True)
        before = sorted(str(p) for p in destination.rglob("*"))
        result = subprocess.run(["sh", "-c", wrong_script], env=env, capture_output=True, text=True)
        assert result.returncode != 0 and "A source is not the folder or file" in result.stdout, result.stdout + result.stderr
        assert before == sorted(str(p) for p in destination.rglob("*")), "nothing is written"
        print("PASS: a folder read as a file stops the copy before writing", flush=True)

        # The inspect asks the host which bind sources are single files, in the same connection.
        inspected = [{"Id": identity, "Name": "/fixture", "State": {"Running": False},
                      "Config": {"Image": "example/app:1", "Env": [], "Cmd": ["serve"]},
                      "HostConfig": {"NetworkMode": "bridge"},
                      "Mounts": [{"Type": "bind", "Source": str(source_dir), "Destination": "/config"},
                                 {"Type": "bind", "Source": str(single), "Destination": "/app/single.yml"}]}]
        answer = root / "inspect.json"
        answer.write_text(__import__("json").dumps(inspected))
        docker.write_text("#!/bin/sh\n"
                          f"if [ \"$2\" = --format ]; then printf '%s\\n' {shlex.quote(str(source_dir))} {shlex.quote(str(single))}; "
                          f"else cat {answer}; fi\n")
        with mock.patch.object(imports, "_source", return_value=src), \
                mock.patch.object(imports, "run_probe", side_effect=real_probe), \
                mock.patch.object(imports, "hardware_features", lambda: []):
            read = imports.inspect_source_container("fixture", "fixture")
        assert {m["path"]: m["file"] for m in read["mounts"]} == {"/config": False, "/app/single.yml": True}, read["mounts"]
        assert read["command"] == ["serve"], read
        print("PASS: the inspect tells a single-file mount from a folder", flush=True)
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)
