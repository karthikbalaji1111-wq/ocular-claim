import argparse
from pathlib import Path

from claimreview.artifacts import write_manifest

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Record a complete model artifact inventory")
    parser.add_argument("directory", type=Path)
    print(write_manifest(parser.parse_args().directory))
