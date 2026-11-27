#!/usr/bin/env python3
"""Check config/secrets.toml before reloading the web app.

    python3 tools/check_secrets.py

RUN THIS AFTER EVERY EDIT TO secrets.toml AND BEFORE CLICKING RELOAD.

The failure it exists to catch is a key written twice. TOML rejects a duplicate
key, config.py calls sys.exit(1) when the file will not load, and the result is
the WHOLE SITE returning 502 — not a broken setting, not a degraded feature, the
site down. It happens easily: the natural way to change a value is to paste a
corrected line in and mean to delete the old one. Nothing warns you, because the
running workers are still serving from the config they loaded at startup. The
site is fine right up to the moment you press Reload, and then it is not.

Reading the file takes a second and turns that into a message on a console.

It also names WHICH INSTANCE the file configures. A duplicate key is not the
only way a secrets file takes the site down: the same file copied between
machines boots perfectly well in the wrong place. ENVIRONMENT is read nowhere
in the tree but config.py, and nothing on a running site displays it, so a
development file landing on PythonAnywhere passes every key-name check
while silently dropping the Secure flag from all three cookies. The three keys
that decide which instance this is are therefore printed by value, before
anything else.

It also lists which key NAMES differ from secrets.toml.template, in both
directions:

  - In the template, not in your file. Usually fine: everything optional is read
    with a default in config.py, so an absent key is not a fault — only a wrong
    value is. Useful after pulling a change that added a setting, and it reads
    the template's commented-out keys too, so optional ones are visible rather
    than hidden.

  - In your file, not in the template. Inert as far as the application is
    concerned: config.py only reads what it asks for. Worth knowing about
    anyway, because a secrets file is where dead credentials go to be forgotten.

No secret VALUES are printed — key names only, plus a length for anything that
looks like a credential. The three instance keys above are mode flags rather
than credentials, which is why those are shown in full. Safe to run with
someone watching, and safe to paste the output into a support ticket or into a
conversation with Claude.

Reads only. Changes nothing. Exit status 1 if the file will not load.
"""

import argparse
import os
import re
import sys
import tomllib

# Matches both "KEY = value" and the template's commented "# KEY = value".
KEY_RE = re.compile(r'^#?\s*([A-Z][A-Z0-9_]*)\s*=', re.M)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=os.path.join(ROOT, "config"),
                   help="directory holding secrets.toml (default: the repo's config/)")
    return p.parse_args()


def load(path):
    """Return (dict, error). A parse failure is the finding, not a traceback."""
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh), None
    except FileNotFoundError:
        return None, f"No secrets.toml at {path}"
    except tomllib.TOMLDecodeError as e:
        return None, (
            f"{path} WILL NOT LOAD: {e}\n\n"
            "  'Cannot overwrite a value' means the same key appears twice — search the\n"
            "  file for that key name and delete the copy you did not mean to keep.\n\n"
            "  DO NOT RELOAD THE WEB APP until this parses. config.py exits on a file it\n"
            "  cannot read, so a Reload now takes the whole site to a 502. The workers\n"
            "  currently running are unaffected; the site is still up."
        )
    except OSError as e:
        return None, f"{path} could not be read: {e}"


def describe(key, value):
    """One line about a key, never revealing what it holds."""
    if isinstance(value, bool):
        return f"{key} = {str(value).lower()}"
    if isinstance(value, str) and not value.strip():
        return f"{key} — EMPTY"
    if isinstance(value, str):
        return f"{key} — set ({len(value)} chars)"
    return f"{key} — set"


def flag(secrets, key, default):
    """Value of a boolean-ish mode key, and whether it was written down."""
    if key not in secrets:
        return default, " (absent — config.py defaults to this)"
    return secrets[key], ""


def report_instance(secrets):
    """Say which instance this file configures, before any key-name comparison.

    Every key here is read by config.py and by nothing else, and none of them is
    visible on a running site, so this is the only place the person about to press
    Reload can see what they are about to deploy.
    """
    environment = secrets.get("ENVIRONMENT", None)
    insecure, insecure_note = flag(secrets, "INSECURE_COOKIES", False)
    demo, demo_note = flag(secrets, "DEMO_MODE", False)

    print("WHICH INSTANCE THIS FILE CONFIGURES")
    if environment is None:
        print("    ENVIRONMENT      — ABSENT")
    else:
        print(f"    ENVIRONMENT      = {environment}")
    print(f"    INSECURE_COOKIES = {str(insecure).lower()}{insecure_note}")
    print(f"    DEMO_MODE        = {str(demo).lower()}{demo_note}")

    notes = []
    if environment is None:
        notes.append(
            "ENVIRONMENT is REQUIRED. config.py exits without it, so a Reload now\n"
            "        takes the whole site to a 502."
        )
    elif environment == "development":
        notes.append(
            "This is a DEVELOPMENT file. On PythonAnywhere it is the wrong file —\n"
            "        check you are not about to deploy a copy from a development machine."
        )
    if insecure:
        notes.append(
            "Cookies will NOT be marked Secure. Correct for a plain-http instance\n"
            "        only; on the live https site it offers every login cookie in clear."
        )
    if demo:
        notes.append(
            "The site will carry the PRACTICE DEMO banner and header colour."
        )

    for note in notes:
        print(f"    !!  {note}")
    if not notes:
        print("    Reads as the live production instance.")
    print()


def main():
    args = parse_args()
    secrets_path = os.path.join(args.config, "secrets.toml")
    template_path = os.path.join(args.config, "secrets.toml.template")

    secrets, error = load(secrets_path)
    if error:
        print(f"PROBLEM: {error}")
        return 1

    print(f"{secrets_path}")
    print(f"  Parses cleanly. {len(secrets)} keys, no duplicates.\n")

    report_instance(secrets)

    try:
        with open(template_path, "r", encoding="utf-8") as fh:
            template_keys = set(KEY_RE.findall(fh.read()))
    except OSError as e:
        print(f"Template could not be read ({e}), so key names were not compared.")
        return 0

    missing = sorted(template_keys - set(secrets))
    extra = sorted(set(secrets) - template_keys)

    print("KEY NAMES vs secrets.toml.template")
    if missing:
        print("  In the template, not in secrets.toml:")
        for key in missing:
            print(f"    {key}")
        print("    (optional keys are read with a default in config.py — absent is not a fault)")
    else:
        print("  In the template, not in secrets.toml: none")
    if extra:
        print("  In secrets.toml, not in the template:")
        for key in extra:
            print(f"    {describe(key, secrets[key])}")
        print("    (config.py does not read these — inert, but check nothing live is here)")
    else:
        print("  In secrets.toml, not in the template: none")

    print("\nSafe to Reload as far as this file is concerned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
