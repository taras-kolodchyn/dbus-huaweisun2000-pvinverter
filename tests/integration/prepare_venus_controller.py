"""Stage verified Venus IPKs outside the checkout without installing packages."""

import argparse
import hashlib
import io
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory

FEED = "https://updates.victronenergy.com/feeds/venus/candidate/packages/scarthgap/"
MANIFEST = Path(__file__).with_name("venus-3.90-beta22.sha256")


def prepare(cache, output, download=False):
    if output.exists() or output.is_symlink():
        raise ValueError("Choose a new directory for the controller runtime")
    with TemporaryDirectory(dir=output.parent) as staging:
        root = Path(staging) / "root"
        root.mkdir()
        for line in MANIFEST.read_text().splitlines():
            digest, relative = line.split()
            package = cache / Path(relative).name
            if not package.exists() and download:
                cache.mkdir(parents=True, exist_ok=True)
                data = subprocess.check_output(
                    [
                        "curl",
                        "--proto",
                        "=https",
                        "--proto-redir",
                        "=https",
                        "-fsSL",
                        "--max-time",
                        "45",
                        "--max-filesize",
                        "6000000",
                        FEED + relative,
                    ]
                )
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError(f"Candidate package changed: {relative}")
                with package.open("xb") as target:
                    target.write(data)
            if hashlib.sha256(package.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Unexpected SHA-256 for {package}")
            compressed = subprocess.check_output(
                ["bsdtar", "-xOf", str(package), "data.tar.zst"]
            )
            data = subprocess.check_output(["zstd", "-dc"], input=compressed)
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                archive.extractall(root, filter="data")
        root.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--download",
        action="store_true",
        help="Fetch missing pinned packages from Victron",
    )
    args = parser.parse_args()
    try:
        prepare(**vars(args))
    except (
        ValueError,
        OSError,
        subprocess.CalledProcessError,
        tarfile.TarError,
    ) as exc:
        parser.error(str(exc))
