"""Sign a prepared APK feed bundle and verify every resulting signature."""

import argparse
import json
from pathlib import Path
import re
import tarfile
import tempfile

from build_feed import ARCH, digest, run
import package_notes

HASH = re.compile(r"[0-9a-f]{64}")


def unpack_candidate(bundle, folder):
    with tarfile.open(bundle) as stream:
        for member in stream.getmembers():
            name = Path(member.name)
            if member.isdir() and str(name) == ARCH:
                continue
            if (not member.isfile() or name.is_absolute() or ".." in name.parts
                    or (str(name) != "manifest.json"
                        and (len(name.parts) != 2 or name.parts[0] != ARCH
                             or not (name.name.endswith(".apk") or name.name == "Packages.adb")))):
                raise ValueError(f"Unexpected candidate member: {member.name}")
        stream.extractall(folder, filter="data")
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest["schema_version"] != 1 or manifest["architecture"] != ARCH or manifest.get("signed"):
        raise ValueError("Expected a prepared unsigned feed manifest")
    expected = {"Packages.adb": manifest["index_sha256"]}
    for entry in manifest["packages"].values():
        asset = entry["asset"]
        if Path(asset).name != asset or not asset.endswith(".apk") or asset in expected:
            raise ValueError(f"Invalid package asset: {asset}")
        expected[asset] = entry["sha256"]
    if not manifest["packages"] or {path.name for path in (folder / ARCH).iterdir()} != set(expected):
        raise ValueError("Candidate package inventory mismatch")
    for asset, sha256 in expected.items():
        if not HASH.fullmatch(sha256) or digest(folder / ARCH / asset) != sha256:
            raise ValueError(f"Candidate checksum mismatch: {asset}")
    return manifest


def sign_feed(bundle, output, key):
    key = key.resolve()
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        manifest = unpack_candidate(bundle, folder)
        image = manifest["builder_image"]
        if not re.fullmatch(r"(?:docker.io/library/)?alpine@sha256:[0-9a-f]{64}", image):
            raise ValueError("Invalid pinned Alpine builder image")
        run("docker", "pull", image)
        keys = folder / "keys"
        keys.mkdir()
        public_key = keys / "k2-unlocked.rsa.pub"
        run("openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public_key))
        key_sha256 = digest(public_key)
        prefix = ("docker", "run", "--rm", "--network", "none",
                  "-v", f"{folder}:/feed", "-v", f"{key}:/private-key:ro", image)

        def apk(*args):
            return run(*prefix, "apk", "--keys-dir", "/feed/keys", *args)

        names = []
        for entry in manifest["packages"].values():
            name = f"/feed/{ARCH}/{entry['asset']}"
            names.append(name)
            if "candidate_sha256" not in entry:
                apk("--allow-untrusted", "adbsign", "--reset-signatures", "--sign-key", "/private-key", name)
            # An unchanged APK from a previous signed feed must retain its signature.
            apk("verify", name)
        apk("mkndx", "--sign-key", "/private-key", "-o", f"/feed/{ARCH}/Packages.adb", *names)
        apk("verify", f"/feed/{ARCH}/Packages.adb")
        if manifest.get("test_only"):
            run(*prefix, "sh", "-ec", """
                mkdir /tmp/root
                apk --root /tmp/root --arch armv7 --keys-dir /feed/keys \\
                    --repositories-file /dev/null --repository /feed/armv7/Packages.adb \\
                    --initdb --no-network add --no-scripts "$@"
            """, "signed-install", *sorted(manifest["packages"]))
        manifest["candidate_index_sha256"] = manifest["index_sha256"]
        manifest["index_sha256"] = digest(folder / ARCH / "Packages.adb")
        for entry in manifest["packages"].values():
            entry.setdefault("candidate_sha256", entry["sha256"])
            entry["sha256"] = digest(folder / ARCH / entry["asset"])
        manifest.update(signed=True, signing_key_sha256=key_sha256)
        notes = manifest.pop('package_notes', {})
        if notes:
            path = folder / package_notes.FILE
            path.write_bytes(package_notes.encode(manifest, notes))
            manifest['release_notes_sha256'] = digest(path)
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        with tarfile.open(output, "w:gz") as stream:
            if notes:
                stream.add(path, arcname=package_notes.FILE)
            for name in ("manifest.json", ARCH, "keys"):
                stream.add(folder / name, arcname=name)
        print(f"Signed {len(names)} APKs and repository index; public key SHA-256: {key_sha256}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sign_feed(args.bundle, args.output, args.private_key)
