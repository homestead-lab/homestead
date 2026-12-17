"""Regenerate the offline, standard-library selector embedded in the one-line installer."""
import base64
import io
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/install.sh"
START = "  base64 -d <<'HOMESTEAD_INSTALL_SELECTOR'\n"
END = "\nHOMESTEAD_INSTALL_SELECTOR\n"
SOURCES = {"__main__.py": ROOT / "scripts/install_combination.py"}
for module in ("homestead_ed25519", "homestead_catalog_signature", "homestead_combinations",
               "homestead_validation_parts"):
    SOURCES[f"{module}.py"] = ROOT / "server" / f"{module}.py"


def bundle():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, path in SOURCES.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            archive.writestr(info, path.read_text(encoding="utf-8").encode("utf-8"))
    return base64.encodebytes(data.getvalue()).decode("ascii").rstrip()


if __name__ == "__main__":
    before, payload = INSTALLER.read_text(encoding="utf-8").split(START)
    _, after = payload.split(END)
    INSTALLER.write_bytes((before + START + bundle() + END + after).encode("utf-8"))
