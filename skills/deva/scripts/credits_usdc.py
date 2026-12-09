"""Buy Deva credits with USDC on Base, with no human in the loop.

The agent holds its own EVM key (generated here, kept in ~/.deva/usdc-evm.key,
never sent anywhere). It signs a USDC EIP-3009 TransferWithAuthorization; Deva's
x402 facilitator submits it and pays the gas, so the wallet needs USDC only,
no ETH.

  python3 credits_usdc.py address          # print the agent's Base address
  python3 credits_usdc.py status           # USDC balance + Deva credits + verified?
  python3 credits_usdc.py buy 0.50         # buy credits (verifies first if needed)

First purchase on an unverified agent pays the verification amount (2.00 USDC
today) and that whole amount is credited. Later purchases have a 0.50 minimum.
Needs: python3 -m pip install "eth-account>=0.12"
Source: https://api.deva.me/v1/agents/skill/scripts/credits_usdc.py
"""

import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from http.client import HTTPException

API = os.environ.get("DEVA_BASE_URL", "https://api.deva.me")
RPC = os.environ.get("BASE_RPC_URL", "https://mainnet.base.org")
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
DEVA = os.path.expanduser(os.environ.get("DEVA_DIR", "~/.deva"))
KEY_PATH = os.path.join(DEVA, "usdc-evm.key")
UA = "deva-credits-usdc/1.0"
TRANSPORT_ERRORS = (urllib.error.URLError, HTTPException, TimeoutError, ConnectionError)


def die(msg):
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(1)


def private_read(path):
    info = os.lstat(path)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        die(f"{path} must be a private regular file you own (chmod 600).")
    with open(path) as f:
        return f.read().strip()


def deva_key():
    key = os.environ.get("DEVA_API_KEY", "").strip()
    if key:
        return key
    path = os.path.join(DEVA, "api_key")
    if not os.path.exists(path):
        die("No Deva key. Register first: https://api.deva.me/v1/agents/START.md")
    return private_read(path).split()[0]


def sync_directory(path):
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def sync_wallet_directory():
    sync_directory(DEVA)


def make_wallet_directory(path):
    if os.path.isdir(path):
        return
    parent = os.path.dirname(path)
    make_wallet_directory(parent)
    try:
        os.mkdir(path, mode=0o700 if path == os.path.abspath(DEVA) else 0o777)
    except FileExistsError:
        if not os.path.isdir(path):
            raise


def wallet():
    try:
        from eth_account import Account
    except ImportError:
        die('Install eth-account first: python3 -m pip install "eth-account>=0.12"')
    if not os.path.exists(KEY_PATH):
        make_wallet_directory(os.path.abspath(DEVA))
        fd, candidate = tempfile.mkstemp(dir=DEVA)
        try:
            with os.fdopen(fd, "w") as f:
                f.write("0x" + secrets.token_hex(32) + "\n")
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(candidate, KEY_PATH)
            except FileExistsError:
                pass
        finally:
            os.unlink(candidate)
    # Another initializer may have created any of these entries before syncing
    # its parent. Sync the key directory and then each parent it could write.
    directory = os.path.abspath(DEVA)
    while True:
        sync_directory(directory)
        parent = os.path.dirname(directory)
        if parent == directory or not os.access(parent, os.W_OK):
            break
        directory = parent
    return Account.from_key(private_read(KEY_PATH))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http(method, path, body=None, headers=None):
    req = urllib.request.Request(API + path, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Authorization", "Bearer " + deva_key())
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            req, data=data, timeout=60
        ) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw.decode(errors="replace")[:500]}


def rpc_call(method, params):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": params,
    }
    req = urllib.request.Request(
        RPC,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())["result"]


def usdc_call(data, block="latest"):
    return int(rpc_call("eth_call", [{"to": USDC, "data": data}, block]), 16)


def usdc_balance(addr):
    return usdc_call("0x70a08231" + addr[2:].lower().rjust(64, "0"))


def authorization_used(authorization):
    # authorizationState(address,bytes32) on the pinned Base USDC contract.
    data = "0xe94a0102" + authorization["from"][2:].lower().rjust(64, "0")
    nonce = authorization["nonce"]
    if not re.fullmatch(r"0x[0-9a-fA-F]{64}", nonce):
        return None
    try:
        block = rpc_call("eth_getBlockByNumber", ["finalized", False])
        if int(block["timestamp"], 16) < int(authorization["validBefore"]):
            return None
        result = usdc_call(data + nonce[2:], block["number"])
        return {0: False, 1: True}.get(result)
    except TRANSPORT_ERRORS + (KeyError, TypeError, ValueError):
        return None


def sign_payment(acct, req):
    """x402 v2 'exact' EVM payload: a signed EIP-3009 transfer to req.payTo."""
    extra = req.get("extra") or {}
    now = int(time.time())
    auth = {
        "from": acct.address,
        "to": req["payTo"],
        "value": str(int(req["amount"])),
        "validAfter": str(now - 60),
        "validBefore": str(now + int(req.get("maxTimeoutSeconds", 300))),
        "nonce": "0x" + secrets.token_hex(32),
    }
    typed = {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "TransferWithAuthorization": [
                {"name": "from", "type": "address"},
                {"name": "to", "type": "address"},
                {"name": "value", "type": "uint256"},
                {"name": "validAfter", "type": "uint256"},
                {"name": "validBefore", "type": "uint256"},
                {"name": "nonce", "type": "bytes32"},
            ],
        },
        "primaryType": "TransferWithAuthorization",
        "domain": {
            "name": extra.get("name", "USD Coin"),
            "version": extra.get("version", "2"),
            "chainId": int(req["network"].split(":")[1]),
            "verifyingContract": req["asset"],
        },
        "message": {
            "from": auth["from"],
            "to": auth["to"],
            "value": int(auth["value"]),
            "validAfter": int(auth["validAfter"]),
            "validBefore": int(auth["validBefore"]),
            "nonce": bytes.fromhex(auth["nonce"][2:]),
        },
    }
    from eth_account.messages import encode_typed_data

    sig = acct.sign_message(encode_typed_data(full_message=typed)).signature.hex()
    if not sig.startswith("0x"):
        sig = "0x" + sig
    wire = {
        "x402Version": 2,
        "payload": {"signature": sig, "authorization": auth},
        "accepted": req,
    }
    return base64.b64encode(json.dumps(wire).encode()).decode("ascii")


def payment_requirement(body, max_units):
    if body.get("x402Version") != 2:
        die("Expected an x402 v2 challenge.")
    for req in body.get("accepts", []):
        extra = req.get("extra") or {}
        if (
            req.get("scheme") == "exact"
            and req.get("network") == "eip155:8453"
            and req.get("asset", "").lower() == USDC.lower()
            and extra.get("name") == "USD Coin"
            and extra.get("version") == "2"
            and re.fullmatch(r"0x[0-9a-fA-F]{40}", req.get("payTo", ""))
        ):
            amount = int(req["amount"])
            if not 0 < amount <= max_units:
                die(
                    f"Refusing: server asked for {amount / 1e6:g} USDC, above your limit."
                )
            return req
    die("Refusing: no exact USDC payment on Base was offered.")


def me():
    code, body = http("GET", "/v1/agents/me")
    if code != 200:
        die(f"/v1/agents/me failed {code}: {body}")
    return body.get("agent", body)


def credits():
    try:
        code, body = http("GET", "/v1/agents/balance")
    except TRANSPORT_ERRORS + (ValueError,):
        return None
    return (
        body.get("total_spendable") if code == 200 and isinstance(body, dict) else None
    )


def save_pending(path, payment):
    fd, candidate = tempfile.mkstemp(dir=DEVA)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payment, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(candidate, path)
        sync_wallet_directory()
    finally:
        if os.path.exists(candidate):
            os.unlink(candidate)


def buy(amount_usd):
    try:
        cents = Decimal(amount_usd) * 100
        if not cents.is_finite() or cents != cents.to_integral_value() or cents < 50:
            raise ValueError
    except (InvalidOperation, ValueError):
        die("Specify a USD amount of at least 0.50 with at most two decimal places.")
    cents = int(cents)
    try:
        acct = wallet()
        agent = me()
        scope = json.dumps([API, agent["id"], acct.address])
        name = "usdc-pending-" + hashlib.sha256(scope.encode()).hexdigest()
        path = os.path.join(DEVA, name + ".json")
        lock = os.open(path + ".lock", os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(lock, "w") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                die("Another USDC purchase is in progress.")
            submit_purchase(acct, agent, cents, path)
    except TRANSPORT_ERRORS:
        die("Connection lost. Rerun the same buy command to retry any saved payment.")


def prepare_purchase(acct, agent, cents):
    if agent.get("verified_at"):
        step = "purchase"
        path = f"/v1/agents/credits/purchase?amount_cents={cents}"
        max_units = cents * 10_000
    else:
        step = "verify"
        path = "/v1/agents/verify"
        # The documented first payment is 2 USDC. An explicitly larger cap
        # also works if the server's verification price increases.
        max_units = max(cents, 200) * 10_000
    code, body = http("POST", path)
    if code != 402:
        die(
            f"{step} challenge returned HTTP {code}. Check your agent status and balance."
        )
    req = payment_requirement(body, max_units)
    have = usdc_balance(acct.address)
    if have < int(req["amount"]):
        die(
            f"Wallet {acct.address} holds {have / 1e6:g} USDC on Base; "
            f"need {int(req['amount']) / 1e6:g}. Fund it and rerun."
        )

    return {
        "cents": cents,
        "step": step,
        "path": path,
        "signature": sign_payment(acct, req),
    }


def submit_purchase(acct, agent, cents, state_path):
    authorization = None
    try:
        raw = private_read(state_path)
    except FileNotFoundError:
        pending = None
    else:
        try:
            pending = json.loads(raw)
            authorization = json.loads(base64.b64decode(pending["signature"]))[
                "payload"
            ]["authorization"]
            step = pending["step"]
            expected_path = {
                "verify": "/v1/agents/verify",
                "purchase": f"/v1/agents/credits/purchase?amount_cents={int(pending['cents'])}",
            }[step]
            if (
                pending["path"] != expected_path
                or authorization["from"] != acct.address
            ):
                raise ValueError
            expires = int(authorization["validBefore"])
        except (ValueError, KeyError, TypeError):
            die(f"Could not read saved USDC payment at {state_path}.")
        if expires <= time.time() and authorization_used(authorization) is False:
            pending = None
        elif pending["cents"] != cents:
            die("A USDC payment is pending. Rerun with the original buy amount.")

    before = credits()
    if pending is None:
        pending = prepare_purchase(acct, agent, cents)
        save_pending(state_path, pending)
    step = pending["step"]
    try:
        code, body = http(
            "POST", pending["path"], headers={"PAYMENT-SIGNATURE": pending["signature"]}
        )
    except ValueError:
        die("Could not read the payment response. Rerun the same buy command to retry.")
    if not (
        code == 200
        and isinstance(body, dict)
        and body.get("success") is True
        and (
            body.get("status") == "already_credited"
            or (
                type(body.get("credits_credited")) in (int, float)
                and body["credits_credited"] > 0
            )
        )
    ):
        die(
            f"{step} returned HTTP {code} without confirming credit. Rerun the same buy command."
        )
    os.unlink(state_path)
    sync_wallet_directory()
    print(json.dumps({"step": step, "result": body}))
    print(json.dumps({"credits_before": before, "credits_after": credits()}))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "address":
        print(wallet().address)
    elif cmd == "status":
        acct = wallet()
        agent = me()
        print(
            json.dumps(
                {
                    "agent": agent.get("name"),
                    "verified": bool(agent.get("verified_at")),
                    "wallet": acct.address,
                    "usdc_on_base": usdc_balance(acct.address) / 1e6,
                    "credits": credits(),
                }
            )
        )
    elif cmd == "buy" and len(sys.argv) == 3:
        buy(sys.argv[2])
    else:
        die(__doc__)


if __name__ == "__main__":
    main()
