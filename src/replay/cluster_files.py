"""Files shared by the isolated cluster collector and the offline checker."""

import hashlib
import json


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", "utf8", newline="\n"
    )
