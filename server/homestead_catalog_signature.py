"""Trust anchor and signed bytes shared by the running server and one-file installer."""
import base64
import json

import homestead_ed25519 as ED25519

PUBLIC_KEY = "3d6f171a7da481ea6e31191dfeb788df65a113df21990646eb3872ea767a7906"


def canonical(document):
    body = {key: value for key, value in document.items() if key != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify(document, key):
    if not key or not isinstance(document, dict):
        return False
    try:
        signature = base64.b64decode(str(document.get("signature") or ""), validate=True)
        return ED25519.verify(bytes.fromhex(key), canonical(document), signature)
    except (ValueError, TypeError):
        return False
