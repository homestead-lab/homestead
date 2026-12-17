"""Install the local PR build in a disposable guest before it sets cluster defaults."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
ASSETS = "/opt/homestead-validation"
RAW = "https://raw.githubusercontent.com/homestead-lab/homestead"


def build(directory, version=None):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("could not identify the checkout")
    image = "docker.io/library/homestead-validation:" + revision
    archive = directory / "homestead-checkout.tar"
    build_args = ["--build-arg", f"REVISION={revision}"]
    if version is not None:
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:-dev\.\d+)?", version):
            raise ValueError("invalid Homestead version for a rehearsal build")
        build_args += ["--build-arg", f"VERSION={version}"]
    subprocess.run(["docker", "build", *build_args, "-t", image, str(ROOT)], check=True)
    # The application creates host-check pods with its compiled helper name.
    # Preload that name in disposable guests too, using the same checkout
    # bytes. Never publish the alias or rely on a prior dev release.
    names = [image]
    if version is not None:
        helper = "ghcr.io/homestead-lab/homestead:" + version
        subprocess.run(["docker", "tag", image, helper], check=True)
        names.append(helper)
    subprocess.run(["docker", "save", "-o", str(archive), *names], check=True)
    return image, archive


def prepare(guest, image, archive):
    # The distribution imports this image before starting its workload controllers.
    # Keep the original installer stages, manifest settings and image pull policy.
    distro = "rke2" if guest.rke2 else "k3s"
    images = f"/var/lib/rancher/{distro}/agent/images"
    guest.ssh(f"sudo mkdir -p {images} {ASSETS}/main/scripts {ASSETS}/main/deploy")
    with archive.open("rb") as stream:
        guest.ssh(f"sudo tee {images}/homestead-checkout.tar >/dev/null", stdin=stream)
    for file in ("scripts/install.sh", "scripts/bootstrap-k3s.sh", "scripts/install-console.sh",
                 "scripts/host-console.py", "deploy/deploy.yaml"):
        content = (ROOT / file).read_text(encoding="utf-8")
        if file in ("scripts/install.sh", "scripts/bootstrap-k3s.sh"):
            content = content.replace(RAW, "file://" + ASSETS)
        if file == "deploy/deploy.yaml":
            content, count = re.subn(r"(?m)^(\s*image: )ghcr\.io/homestead-lab/homestead:\S+$",
                                     lambda m: m[1] + image, content)
            if not count:
                raise ValueError("could not identify Homestead's images in the install manifest")
        guest.ssh(f"sudo tee {ASSETS}/main/{file} >/dev/null", input_text=content)

    return f"{ASSETS}/main/scripts/install.sh"
