"""Generate the storage experiment's 2 GiB source. Never replace an existing file."""
import argparse
import hashlib
from pathlib import Path


def generate(path):
    with path.open("xb") as target:
        for index in range(2048):
            seed = b"SwarmDownload/storage/v1/" + index.to_bytes(4, "big")
            target.write(hashlib.shake_256(seed).digest(1024 * 1024))
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    print(generate(parser.parse_args().path))
