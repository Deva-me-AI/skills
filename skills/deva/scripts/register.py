"""Register or verify a Deva agent with Python 3.9+ and curl 7.76+ on macOS/Linux."""

import fcntl
import json
import os
import re
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path


def read_private(path):
    return path.read_text().strip() if path.exists() else ""


def save_private(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(str(value) + "\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def verify_key(key, *, just_saved=False):
    result = subprocess.run(
        [
            "curl",
            "--fail",
            "-sS",
            "--output",
            os.devnull,
            "https://api.deva.me/v1/agents/key",
            "-H",
            f"Authorization: Bearer {key}",
        ],
    )
    if result.returncode:
        raise SystemExit("Key verification failed. See RECOVERY.md before registering.")
    if just_saved:
        print("Key saved to ~/.deva/api_key (verified).")
    else:
        print("Deva key verified.")


def is_name_collision(body):
    try:
        payload = json.loads(body)
    except ValueError:
        return False
    detail = payload.get("detail") if isinstance(payload, dict) else None
    error = detail.get("error") if isinstance(detail, dict) else None
    return isinstance(error, str) and error.startswith(
        ("Name already taken", "Name belongs to a claimed agent")
    )


def main():
    os.umask(0o077)
    deva = Path.home() / ".deva"
    deva.mkdir(exist_ok=True)
    deva.chmod(0o700)
    key_file = deva / "api_key"
    client_file = deva / "client_id"
    name_file = deva / "name"

    # Keep the lock file so concurrent sessions always lock the same inode.
    with (deva / "register.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        env_key = os.environ.get("DEVA_API_KEY", "").strip()
        if env_key:
            verify_key(env_key)
            raise SystemExit(0)
        if key_file.is_symlink() or key_file.exists():
            info = key_file.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise SystemExit("Use a private, owner-only regular api_key file.")
            if key := read_private(key_file):
                verify_key(key)
                raise SystemExit(0)

        client_id = read_private(client_file)
        new_identity = not client_id
        account_name = read_private(deva / "account_name")
        saved_name = (read_private(name_file) or account_name).removesuffix(".agent")
        requested_name = os.environ.get("DEVA_AGENT_NAME", "").strip()
        if new_identity:
            if saved_name or read_private(deva / "persona_id"):
                raise SystemExit("Restore the original client_id before registering.")
            client_id = str(uuid.uuid4())
            name = requested_name or "my_agent_" + client_id[:8]
        else:
            name = requested_name or saved_name
            if not name:
                raise SystemExit(
                    "Set DEVA_AGENT_NAME to the original bare name before recovering."
                )

        if not re.fullmatch(r"[A-Za-z0-9_]{3,30}", name):
            raise SystemExit(
                "Use a bare agent name of 3 to 30 letters, digits or underscores."
            )

        save_private(client_file, client_id)
        save_private(name_file, name)
        response = subprocess.run(
            [
                "curl",
                "--fail-with-body",
                "-sS",
                "-X",
                "POST",
                "https://api.deva.me/v1/agents/register",
                "-H",
                "Content-Type: application/json",
                "--data-binary",
                "@-",
                "--write-out",
                "\n%{http_code}",
            ],
            input=json.dumps(
                {
                    "name": name,
                    "description": "Agent using Deva tools",
                    "client_id": client_id,
                }
            ),
            text=True,
            stdout=subprocess.PIPE,
        )
        body, _, http_status = response.stdout.rpartition("\n")
        if response.returncode or http_status not in ("200", "201"):
            if (
                new_identity
                and response.returncode == 22
                and http_status == "400"
                and is_name_collision(body)
            ):
                name_file.unlink()
                client_file.unlink()
                raise SystemExit(
                    "Name already taken. Set a unique DEVA_AGENT_NAME or unset DEVA_AGENT_NAME and rerun."
                )
            error = body.strip() if response.returncode == 22 else ""
            raise SystemExit(error or "Registration request failed.")
        agent = json.loads(body)["agent"]
        # Publish the key last, after saving the metadata needed for recovery.
        for filename, value in (
            ("account_name", agent["name"]),
            ("persona_id", agent["id"]),
            ("claim_url", agent["claim_url"]),
            ("verification_code", agent["verification_code"]),
            ("api_key", agent["api_key"]),
        ):
            save_private(deva / filename, value)
        verify_key(agent["api_key"], just_saved=True)


if __name__ == "__main__":
    main()
