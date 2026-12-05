#!/usr/bin/env python3
"""test_no_personal_data.py: no tracked file names the owner, their admin account or their résumé.

WHY THIS EXISTS. The repository is PUBLIC. A scan on 2026-12-05 found, in files on the branch
about to ship: the owner's full name on the home page and in three test fixtures, the admin
account's username in a handover doc, a real phone number, and bullets from the owner's real
résumé used as a test fixture. The owner's rule since then is that nothing personal goes into
this repository. This suite is that rule as a gate, so it holds after the people who read the
scan have moved on.

WHY DIGESTS. A list of the forbidden strings in plain text would publish the very strings it
guards. Each term is compared as a salted SHA-256 digest of a lowercased word, a word pair, or
an email domain. A digest of a name is still guessable by anyone who already suspects the name,
so this keeps the list from being READ, not from being confirmed. That is why phone numbers and
anything secret are NOT listed here: a digest of a ten-digit number can be searched.

TO ADD A TERM, print its line and paste only that, never the term, here or in a commit message:
    python scripts/test_no_personal_data.py --digest "first last"
    python scripts/test_no_personal_data.py --digest "@example.edu"

WHAT IT READS: every file `git ls-files` lists from the repository root (the parent of this app,
which holds three projects, all of them public), except binary formats and files over 5 MB. The
large files are corpus data built from public job postings (idf.json and its like).

ALLOWED: LICENSE, which has to name a copyright holder. Whether that stays the owner's name is
the owner's call.
"""
import hashlib
import os
import re
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FORBIDDEN = {
    "b37db93d434c3d50acab658f",  # the owner's full name
    "af8ddd48f6c853f50801be37",  # the owner's full name
    "0be8bfbfc329a463233d07e2",  # the owner's full name
    "1f8e309e2c20bb81d3640939",  # the admin account's username
    "b76f6d0ed2ebdeea8ea15962",  # an employer on the owner's résumé
    "b368697d728c895b79609775",  # the owner's university mail domain
}
ALLOWED_FILES = {"LICENSE"}
SKIP_EXT = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".woff", ".woff2", ".ttf", ".otf",
            ".pdf", ".zip", ".gz", ".xlsx", ".xls", ".docx", ".mp4", ".mov", ".bin", ".db")
MAX_BYTES = 5 * 1024 * 1024
_WORD = re.compile(r"[a-z0-9]+")
_DOMAIN = re.compile(r"@([a-z0-9-]+(?:\.[a-z0-9-]+)+)")


def digest(term):
    return hashlib.sha256(("owlhire-pii:" + term.lower()).encode("utf-8")).hexdigest()[:24]


def terms_in(text):
    """Every word, adjacent word pair and email domain (with each parent domain) in the text,
    lowercased. A pair spans punctuation, so first_last and First-Last both count."""
    low = text.lower()
    words = _WORD.findall(low)
    out = set(words)
    out.update("%s %s" % pair for pair in zip(words, words[1:]))
    for dom in _DOMAIN.findall(low):
        parts = dom.split(".")
        out.update("@" + ".".join(parts[i:]) for i in range(len(parts) - 1))
    return out


def hits_in(text, forbidden):
    return sorted({digest(t) for t in terms_in(text)} & forbidden)


def tracked_files():
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=APP, capture_output=True,
                          text=True, check=True).stdout.strip()
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True,
                            check=True).stdout.split(b"\0")
    return root, [p.decode("utf-8", "replace") for p in listed if p]


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--digest":
        print('    "%s",  # <say what it is, not what it says>' % digest(sys.argv[2]))
        return 0
    failed = 0

    # The scanner itself, on a planted term, so a broken tokenizer cannot pass silently.
    canary = {digest("zebra quartz"), digest("@canary.example")}
    for text, want in (("Built by Zebra Quartz.", 1), ("zebra_quartz_cv.docx", 1),
                       ("mail z@dept.canary.example", 1), ("quartz zebra", 0),
                       ("zebraquartz", 0), ("", 0)):
        got = len(hits_in(text, canary))
        ok = got == want
        failed += not ok
        print("%s  canary %r -> %d hit(s), want %d" % ("ok  " if ok else "FAIL", text, got, want))

    root, files = tracked_files()
    scanned = 0
    bad = []
    for rel in files:
        if rel in ALLOWED_FILES or rel.lower().endswith(SKIP_EXT):
            continue
        path = os.path.join(root, rel)
        try:
            if os.path.getsize(path) > MAX_BYTES:
                continue
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", "ignore")
        except OSError:
            continue  # listed but absent in this checkout (a sparse or partial clone)
        scanned += 1
        found = hits_in(text, FORBIDDEN)
        if found:
            bad.append((rel, found))
    ok = scanned > 500 and not bad
    print("%s  %d tracked files scanned, %d name personal data" % (
        "ok  " if ok else "FAIL", scanned, len(bad)))
    for rel, found in bad:
        # The digest, never the matched text: this output lands in public CI logs.
        print("      %s  (digest %s)" % (rel, ", ".join(found)))
    failed += not ok
    if failed:
        print("%d FAILED" % failed)
        return 1
    print("All personal-data checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
