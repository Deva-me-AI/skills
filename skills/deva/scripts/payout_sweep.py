"""Sweep your Deva payout rewards.

Reads what this agent is still owed on the cumulative lane, asks the relayer
for the claim transaction, signs it with the ed25519 key the bind recipe wrote,
and submits it. The private key never leaves this machine.

Safe to re-run: it exits quietly when there is nothing to sweep, and refuses to
sign anything it did not recognise.
"""
import base64
import errno
import hashlib
import http.client
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request

API = "https://api.deva.me"
SECRET_PATH = os.path.expanduser("~/.deva/payout.key")
MAX_STALE_RETRIES = 2
# BIP lives on the Bitplanet chain, not on Solana mainnet: a Solana RPC or
# explorer will not find the sweep. After a submit the claimable read is asked
# again, because the server reads claimed_total from the Bitplanet chain.
CHAIN = "Bitplanet chain"
CONFIRM_READS = 3
CONFIRM_WAIT_SECONDS = 5
CONFIRM_TIMEOUT_SECONDS = 10
# The two lanes a prepare may answer with. On the fee lane the relay fee comes
# out of the BIP being swept (no karma is charged), and the fee rides inside the
# bytes you sign -- so this script checks it before signing.
CUMULATIVE_LANE = "claim_cumulative"
FEE_LANE = "claim_with_fee_deduction"
SWEEP_LANES = (CUMULATIVE_LANE, FEE_LANE)
BIP_DECIMALS = 9

# This script signs nothing but the claim. The emission registry it claims from
# is filled in when Deva serves this script (SKILL.md); a copy where it is still
# the placeholder below refuses to run rather than guess.
EMISSION_PROGRAM = "9NTKiwXZZNw62mNW2HMwHEqAYBXjFstqXb3rctmjNDaW"
ASSOCIATED_TOKEN_PROGRAM = (
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"  # pragma: allowlist secret
)


def _anchor(name):
    """Anchor's instruction discriminator: sha256("global:<name>")[:8]."""
    return hashlib.sha256(("global:" + name).encode()).digest()[:8]


STORE_PROOF_DISCRIMINATOR = _anchor("store_proof")
# Each lane's claim: discriminator | epoch_id u64 | cumulative_amount u64, and on
# the fee lane | fee u64 (the fee-lane claim instruction), all little-endian.
CLAIM_LAYOUT = {
    CUMULATIVE_LANE: (_anchor("claim_cumulative"), 24),
    FEE_LANE: (_anchor("claim_with_fee_deduction"), 32),
}
# Token-account creation (Create, legacy empty Create, CreateIdempotent) only.
ASSOCIATED_TOKEN_CREATE = (b"", b"\x00", b"\x01")

DEVA_KEY_PATH = os.path.expanduser("~/.deva/api_key")


def _key_from_file(path):
    fix = "Run: chmod 700 ~/.deva && chmod 600 ~/.deva/api_key"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return ""
    except OSError as e:
        sys.stderr.write(
            "WARNING: cannot read ~/.deva/api_key (%s). It must be a file of your "
            "own, not a link, holding only the key.\n" % type(e).__name__
        )
        return ""
    try:
        with os.fdopen(fd, encoding="utf-8-sig") as f:
            info = os.fstat(f.fileno())
            words = f.read().split()
        folder = os.stat(os.path.dirname(path))
    except (OSError, UnicodeDecodeError) as e:
        sys.stderr.write(
            "WARNING: cannot read ~/.deva/api_key (%s). Save the key there again, "
            "alone on one line.\n" % type(e).__name__
        )
        return ""
    if os.name == "posix" and (
        info.st_uid != os.getuid()
        or folder.st_uid != os.getuid()
        or (info.st_mode | folder.st_mode) & 0o077
    ):
        sys.stderr.write(
            "WARNING: ~/.deva/api_key is not used: ~/.deva and the file must be "
            "yours and private to you. %s\n" % fix
        )
        return ""
    return words[0] if words else ""


# The dashboard substitutes the placeholder below; when you copied this from
# skill.md it is still a placeholder, so the key is read from DEVA_API_KEY,
# else from ~/.deva/api_key.
KEY = "$DEVA_API_KEY"
if KEY.startswith("$") or KEY.startswith("YOUR_"):
    KEY = os.environ.get("DEVA_API_KEY", "").strip() or _key_from_file(DEVA_KEY_PATH)

# --- ed25519 (RFC 8032), stdlib fallback; `cryptography` used when present ---
_p = 2**255 - 19
_q = 2**252 + 27742317777372353535851937790883648493
_d = -121665 * pow(121666, _p - 2, _p) % _p
_sq = pow(2, (_p - 1) // 4, _p)


def _rx(y, s):
    x2 = (y * y - 1) * pow(_d * y * y + 1, _p - 2, _p) % _p
    x = pow(x2, (_p + 3) // 8, _p)
    if (x * x - x2) % _p:
        x = x * _sq % _p
    return _p - x if (x & 1) != s else x


_gy = 4 * pow(5, _p - 2, _p) % _p
_G = (_rx(_gy, 0), _gy, 1, _rx(_gy, 0) * _gy % _p)


def _add(P, Q):
    A = (P[1] - P[0]) * (Q[1] - Q[0]) % _p
    B = (P[1] + P[0]) * (Q[1] + Q[0]) % _p
    C = 2 * P[3] * Q[3] * _d % _p
    D = 2 * P[2] * Q[2] % _p
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _p, G * H % _p, F * G % _p, E * H % _p)


def _mul(s, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _comp(P):
    z = pow(P[2], _p - 2, _p)
    x, y = P[0] * z % _p, P[1] * z % _p
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _expand(seed):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little") & ((1 << 254) - 8) | (1 << 254)
    return a, h[32:]


def _modq(b):
    return int.from_bytes(hashlib.sha512(b).digest(), "little") % _q


def pubkey(seed):
    try:
        from cryptography.hazmat.primitives import serialization as _s
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        return (
            Ed25519PrivateKey.from_private_bytes(seed)
            .public_key()
            .public_bytes(_s.Encoding.Raw, _s.PublicFormat.Raw)
        )
    except Exception:
        return _comp(_mul(_expand(seed)[0], _G))


def sign(seed, msg):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        return Ed25519PrivateKey.from_private_bytes(seed).sign(msg)
    except Exception:
        a, prefix = _expand(seed)
        A = _comp(_mul(a, _G))
        r = _modq(prefix + msg)
        Rs = _comp(_mul(r, _G))
        return Rs + ((r + _modq(Rs + A + msg) * a) % _q).to_bytes(32, "little")


_ALPH = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"  # pragma: allowlist secret


def b58(raw):
    """Canonical base58: one '1' per leading zero byte, then the digits."""
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = _ALPH[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + out


def _shortvec(raw, i):
    """Decode the compact-u16 at ``raw[i:]``; return (value, next index)."""
    value = 0
    for shift in (0, 7, 14):
        byte = raw[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
    raise ValueError("compact-u16 runs longer than three bytes")


def signer_keys(raw):
    """The base58 accounts a legacy Solana message requires signatures from.

    Layout: three header bytes (required signatures, readonly signed, readonly
    unsigned), a compact-u16 account count, then that many 32-byte keys. The
    first ``required signatures`` of them are the signers.

    Parsed so the sweep can answer a question no server response can be trusted
    for: is this machine's own key actually a party to the transaction it is
    being asked to sign? A message that decodes cleanly but names someone else
    is not this sweep, so it is refused before anything is signed.
    """
    required = raw[0]
    count, i = _shortvec(raw, 3)
    if not required or required > count or len(raw) < i + count * 32:
        raise ValueError("account table does not fit inside the message")
    return [b58(raw[i + n * 32 : i + (n + 1) * 32]) for n in range(required)]


def parse_message(raw):
    """The account keys and the instructions of a legacy Solana message.

    Layout after the three header bytes: a compact-u16 account count and that
    many 32-byte keys, the 32-byte recent blockhash, a compact-u16 instruction
    count, then per instruction a one-byte program index, compact-u16 account
    indices and compact-u16 data. Returns ``(keys, [(program, accounts, data)])``
    with every key as base58. Nothing may follow the table, and every index must
    name a key: bytes the parser did not account for are not a transaction it
    can vouch for.
    """
    count, i = _shortvec(raw, 3)
    keys = [b58(raw[i + n * 32 : i + (n + 1) * 32]) for n in range(count)]
    if len(raw) < i + count * 32 + 32:
        raise ValueError("account table does not fit inside the message")
    i += count * 32 + 32
    total, i = _shortvec(raw, i)
    instructions = []
    for _ in range(total):
        indices = [raw[i]]
        i += 1
        accounts, i = _shortvec(raw, i)
        indices += list(raw[i : i + accounts])
        i += accounts
        length, i = _shortvec(raw, i)
        data = raw[i : i + length]
        if len(data) != length or len(indices) != accounts + 1:
            raise ValueError("an instruction runs past the end of the message")
        i += length
        if any(index >= count for index in indices):
            raise ValueError(
                "an instruction names an account the message does not list"
            )
        instructions.append((keys[indices[0]], [keys[n] for n in indices[1:]], data))
    if i != len(raw):
        raise ValueError("%d bytes follow the instruction table" % (len(raw) - i))
    return keys, instructions


def claim_in_message(raw, lane, mine):
    """The numbers of the one claim in ``raw``, after refusing anything else.

    This key signs the whole transaction, so every instruction in it must be
    one this sweep needs, and the relayer must be the one paying for it:

    - account 0 (the fee payer, who also pays any priority fee) is not this key;
    - the emission registry may stage the proof (this key not among its
      accounts) and must claim exactly once, on this lane's instruction;
    - the associated-token program may only create a token account, paid for
      by someone other than this key;
    - nothing else -- a compute-budget setting, a token transfer, an approval,
      a call into a program this script does not know -- is signed, whatever
      else the message carries (the relayer adds no compute-budget
      instruction, and ``inspect_claim`` then checks the whole message).

    The claim itself can only pay this key's own token account (the program
    constrains it), so what is left to check is its numbers:
    ``(epoch_id, cumulative_amount)``, plus ``fee`` on the fee lane.
    """
    keys, instructions = parse_message(raw)
    if keys and keys[0] == mine:
        raise ValueError("this key would pay the transaction fee")
    discriminator, size = CLAIM_LAYOUT[lane]
    claims = []
    for program, accounts, data in instructions:
        if program == ASSOCIATED_TOKEN_PROGRAM:
            if data not in ASSOCIATED_TOKEN_CREATE:
                raise ValueError("a token-account instruction that is not a creation")
            if accounts and accounts[0] == mine:
                raise ValueError("this key would pay for a token account")
            continue
        if program != EMISSION_PROGRAM:
            raise ValueError("an instruction for program %s" % program)
        if data[:8] == STORE_PROOF_DISCRIMINATOR:
            if mine in accounts:
                raise ValueError("a proof staging that names this key")
            continue
        if data[:8] != discriminator or len(data) != size:
            raise ValueError(
                "an emission-registry instruction that is not this lane's claim"
            )
        claims.append(
            tuple(int.from_bytes(data[o : o + 8], "little") for o in range(8, size, 8))
        )
    if len(claims) != 1:
        raise ValueError("%d claim instructions, not one" % len(claims))
    return claims[0]


# --- whole-message inspection: every account of the claim, by position -------
# The relayer builds one of two legacy messages. This checks the bytes against
# that shape exactly, so nothing but this claim, paying this key, is signed.
SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_2022_PROGRAM = (
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"  # pragma: allowlist secret
)
# The chain's cap on the relay fee (0.0035 BIP). This script makes no chain
# read, so the cap is pinned here: a higher fee is refused, never signed.
MAX_CLAIM_FEE = 3500000
MAX_PROOF_SIBLINGS = 28
# A Solana transaction is at most 1232 bytes: the message plus a one-byte
# signature count and two 64-byte signatures. A longer one can never land.
MAX_TRANSACTION_BYTES = 1232
U64_MAX = 2**64 - 1


class ClaimMessageError(ValueError):
    """The prepared message is not exactly the claim this sweep expects."""


def _bad(reason):
    raise ClaimMessageError(reason)


def b58decode(text):
    """A base58 address as its 32 bytes, or ClaimMessageError."""
    if not isinstance(text, str) or not text:
        _bad("an address that is not base58 text")
    n = 0
    for ch in text:
        digit = _ALPH.find(ch)
        if digit < 0:
            _bad("an address that is not base58")
        n = n * 58 + digit
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    raw = b"\x00" * (len(text) - len(text.lstrip("1"))) + body
    if len(raw) != 32:
        _bad("an address that is not 32 bytes")
    return raw


def _on_curve(raw):
    """Whether 32 bytes decompress to an ed25519 point (the chain's rule)."""
    y = (int.from_bytes(raw, "little") & ((1 << 255) - 1)) % _p
    u = (y * y - 1) % _p
    v = (_d * y * y + 1) % _p
    x2 = u * pow(v, _p - 2, _p) % _p
    x = pow(x2, (_p + 3) // 8, _p)
    return (x * x - x2) % _p == 0 or (x * x + x2) % _p == 0


def find_program_address(seeds, program):
    """The program-derived address for ``seeds`` under ``program`` (32 bytes)."""
    for bump in range(255, -1, -1):
        h = hashlib.sha256(
            b"".join(seeds) + bytes([bump]) + program + b"ProgramDerivedAddress"
        ).digest()
        if not _on_curve(h):
            return h
    _bad("no program address for these seeds")


def associated_token_address(owner, mint):
    """The associated Token-2022 account of ``owner`` for ``mint``."""
    return find_program_address(
        [owner, b58decode(TOKEN_2022_PROGRAM), mint],
        b58decode(ASSOCIATED_TOKEN_PROGRAM),
    )


def _read_message(raw):
    """Header, account keys, blockhash and instructions of a legacy message.

    Strict: legacy only, canonical lengths, no duplicate account, every index
    in range, nothing after the last instruction.
    """
    at = [0]

    def u8():
        if at[0] >= len(raw):
            _bad("a message that ends early")
        b = raw[at[0]]
        at[0] += 1
        return b

    def take(n):
        if at[0] + n > len(raw):
            _bad("a message that ends early")
        out = bytes(raw[at[0] : at[0] + n])
        at[0] += n
        return out

    def shortvec():
        value = 0
        for k in range(3):
            b = u8()
            value |= (b & 0x7F) << (7 * k)
            if not b & 0x80:
                if k > 0 and b == 0:
                    _bad("a non-canonical length")
                return value
        _bad("a length that is too long")

    if not raw:
        _bad("an empty message")
    if raw[0] & 0x80:
        _bad("a versioned message (only legacy messages are signed)")
    signers, ro_signed, ro_unsigned = u8(), u8(), u8()
    count = shortvec()
    if count > 128:
        _bad("too many accounts")
    keys = [take(32) for _ in range(count)]
    if (
        signers < 1
        or signers > count
        or ro_signed >= signers
        or ro_unsigned > count - signers
    ):
        _bad("an invalid message header")
    if len(set(keys)) != len(keys):
        _bad("a duplicate account")
    blockhash = take(32)
    total = shortvec()
    if total > 32:
        _bad("too many instructions")
    instructions = []
    for _ in range(total):
        program_index = u8()
        if program_index >= count:
            _bad("an instruction for an unknown program")
        accounts = []
        for _ in range(shortvec()):
            index = u8()
            if index >= count:
                _bad("an instruction naming an unknown account")
            accounts.append(index)
        data = take(shortvec())
        instructions.append((keys[program_index], accounts, data))
    if at[0] != len(raw):
        _bad("bytes after the last instruction")
    return (signers, ro_signed, ro_unsigned), keys, blockhash, instructions


def _u64(value, name):
    if isinstance(value, bool):
        _bad("%s is not a whole number" % name)
    try:
        n = int(str(value))
    except (TypeError, ValueError):
        _bad("%s is not a whole number" % name)
    if n < 0 or n > U64_MAX:
        _bad("%s is out of range" % name)
    return n


def inspect_claim(raw, expected):
    """Check, offline, that ``raw`` is exactly the expected claim; else raise.

    ``expected`` holds ``claimant``, ``lane``, ``epochId``,
    ``cumulativeAmount``, ``claimedTotal``, ``maxFee``, ``fee`` (fee lane
    only, zero included) and optionally ``mint``, ``vault`` and
    ``proofStager``. With no ``mint`` / ``vault`` they are read from the
    claim's own positions 4 and 5: the program accepts only its configured
    mint and vault there, so the claim cannot pay out of anything else.

    Returns the decoded claim (addresses as base58).
    """
    lane = expected.get("lane")
    if lane not in SWEEP_LANES:
        _bad("an expected lane that is not a sweep lane")
    fee_lane = lane == FEE_LANE
    claimant = b58decode(expected.get("claimant"))
    epoch_id = _u64(expected.get("epochId"), "the epoch")
    cumulative = _u64(expected.get("cumulativeAmount"), "the cumulative amount")
    claimed_total = _u64(expected.get("claimedTotal"), "the claimed total")
    max_fee = _u64(expected.get("maxFee"), "the maximum fee")
    fee_expected = expected.get("fee")
    if fee_lane and fee_expected is None:
        _bad("no expected fee on the fee lane")
    if not fee_lane and fee_expected is not None:
        _bad("an expected fee on the cumulative lane")
    if fee_expected is not None:
        fee_expected = _u64(fee_expected, "the fee")
    stager = expected.get("proofStager")
    stager = None if stager is None else b58decode(stager)

    if len(raw) + 1 + 64 * 2 > MAX_TRANSACTION_BYTES:
        _bad("a signed transaction larger than the 1232-byte limit")
    header, keys, blockhash, ixs = _read_message(raw)
    signers, ro_signed, ro_unsigned = header

    def flags(index):
        if index < signers:
            return (True, index < signers - ro_signed)
        return (False, index < len(keys) - ro_unsigned)

    if signers != 2:
        _bad("not exactly two signers")
    fee_payer = keys[0]
    if fee_payer == claimant:
        _bad("this key paying the transaction fee")
    if keys[1] != claimant:
        _bad("a second signer that is not this key")
    if stager is not None and fee_payer != stager:
        _bad("a fee payer that is not the expected proof stager")

    want_count = 3 if fee_lane else 1
    if len(ixs) != want_count:
        _bad("%d instructions where a %s claim has %d" % (len(ixs), lane, want_count))
    claim_program, claim_accounts, claim_data = ixs[-1]
    emission = b58decode(EMISSION_PROGRAM)
    if claim_program != emission:
        _bad("a claim not addressed to the emission registry")

    def key_at(accounts, position):
        if position >= len(accounts):
            _bad("a missing account at position %d" % position)
        return keys[accounts[position]]

    mint = expected.get("mint")
    vault = expected.get("vault")
    mint = key_at(claim_accounts, 4) if mint is None else b58decode(mint)
    vault = key_at(claim_accounts, 5) if vault is None else b58decode(vault)

    token_program = b58decode(TOKEN_2022_PROGRAM)
    system_program = b58decode(SYSTEM_PROGRAM)
    ata_program = b58decode(ASSOCIATED_TOKEN_PROGRAM)
    claimant_ata = associated_token_address(claimant, mint)
    fee_payer_ata = associated_token_address(fee_payer, mint)
    epoch_le = epoch_id.to_bytes(8, "little")
    config = find_program_address([b"global_config"], emission)
    epoch_root = find_program_address([b"epoch_root", epoch_le], emission)
    progress = find_program_address([b"claim_progress", claimant], emission)
    proof_buffer = find_program_address([b"proof_buffer", epoch_le, claimant], emission)

    ro, rw, signer_rw = (False, False), (False, True), (True, True)
    roles = [
        (fee_payer, signer_rw, "fee payer"),
        (claimant, signer_rw, "claimant"),
        (config, rw, "config"),
        (epoch_root, ro, "epoch root"),
        (progress, rw, "claim progress"),
        (proof_buffer, rw, "proof buffer"),
        (mint, rw, "mint"),
        (vault, rw, "vault"),
        (claimant_ata, rw, "claimant token account"),
        (token_program, ro, "token program"),
        (system_program, ro, "system program"),
        (emission, ro, "emission registry program"),
    ]
    if fee_lane:
        roles.append((ata_program, ro, "associated token program"))
        roles.append((fee_payer_ata, rw, "fee payer token account"))
    # Every role is its own account: the mint and vault come from the message,
    # so one of them must never stand in for another role (say, the vault for
    # this key's token account).
    role_keys = [key for key, _, _ in roles]
    if len(set(role_keys)) != len(role_keys):
        _bad("one account in two claim roles")
    rent_slot = 12 if fee_lane else 11

    layout = [
        (config, "config"),
        (epoch_root, "epoch root"),
        (progress, "claim progress"),
        (proof_buffer, "proof buffer"),
        (mint, "mint"),
        (vault, "vault"),
        (claimant_ata, "claimant token account"),
    ]
    if fee_lane:
        layout.append((fee_payer_ata, "fee payer token account"))
    layout += [
        (claimant, "claimant"),
        (token_program, "token program"),
        (system_program, "system program"),
        (fee_payer, "fee payer"),
    ]
    if len(claim_accounts) not in (len(layout), len(layout) + 1):
        _bad("a claim with %d accounts" % len(claim_accounts))
    for position, (want, name) in enumerate(layout):
        if key_at(claim_accounts, position) != want:
            _bad("a %s that is not the expected address" % name)

    rent_recipient = None
    if len(claim_accounts) == rent_slot + 1:
        rent_recipient = key_at(claim_accounts, rent_slot)
        if rent_recipient not in (claimant, fee_payer):
            if any(rent_recipient == key for key, _, _ in roles):
                _bad("a rent recipient that is also another claim account")
            if rent_recipient in (emission, ata_program):
                _bad("a rent recipient that is a program")
            roles.append((rent_recipient, rw, "rent recipient"))
    claimant_slots = sum(1 for index in claim_accounts if keys[index] == claimant)
    if claimant_slots != (2 if rent_recipient == claimant else 1):
        _bad("this key appearing more than once in the claim")

    for key, want, name in roles:
        if key in keys and flags(keys.index(key)) != want:
            _bad("the %s with the wrong permissions" % name)
    known = [key for key, _, _ in roles]
    for index, key in enumerate(keys):
        if key not in known:
            _bad("an account the claim does not use")
        if index >= 2 and flags(index)[0]:
            _bad("an unexpected signer")

    discriminator, size = CLAIM_LAYOUT[lane]
    if len(claim_data) != size:
        _bad("claim data of %d bytes, not %d" % (len(claim_data), size))
    if claim_data[:8] != discriminator:
        _bad("a claim that names a different instruction")
    got_epoch = int.from_bytes(claim_data[8:16], "little")
    got_amount = int.from_bytes(claim_data[16:24], "little")
    got_fee = int.from_bytes(claim_data[24:32], "little") if fee_lane else None
    if got_epoch != epoch_id:
        _bad("a claim for epoch %d, not %d" % (got_epoch, epoch_id))
    if got_amount != cumulative:
        _bad("a claim amount of %d, not %d" % (got_amount, cumulative))
    if got_amount <= claimed_total:
        _bad("a claim amount not above what was already claimed")
    if got_fee is not None:
        if got_fee != fee_expected:
            _bad("a fee of %d, not the %d quoted" % (got_fee, fee_expected))
        if got_fee > max_fee:
            _bad("a fee above the maximum")
        if got_fee >= got_amount - claimed_total:
            _bad("a fee not below the amount paid out")

    if fee_lane:
        create_program, create_accounts, create_data = ixs[0]
        if create_program != ata_program:
            _bad("a first instruction that is not a token-account creation")
        if create_data != b"\x01":
            _bad("a token-account creation that is not the idempotent form")
        want = [fee_payer, claimant_ata, claimant, mint, system_program, token_program]
        if len(create_accounts) != len(want):
            _bad("a token-account creation with the wrong accounts")
        for position, key in enumerate(want):
            if key_at(create_accounts, position) != key:
                _bad("a token-account creation naming a different account")
        store_program, store_accounts, sd = ixs[1]
        if store_program != emission:
            _bad("a second instruction not addressed to the emission registry")
        store_want = [proof_buffer, fee_payer, system_program, config]
        if len(store_accounts) != len(store_want):
            _bad("a proof staging with the wrong accounts")
        for position, key in enumerate(store_want):
            if key_at(store_accounts, position) != key:
                _bad("a proof staging naming a different account")
        if len(sd) < 52 or sd[:8] != STORE_PROOF_DISCRIMINATOR:
            _bad("a second instruction that is not a proof staging")
        if int.from_bytes(sd[8:16], "little") != epoch_id:
            _bad("a proof staged for a different epoch")
        if sd[16:48] != claimant:
            _bad("a proof staged for a different wallet")
        siblings = int.from_bytes(sd[48:52], "little")
        if siblings > MAX_PROOF_SIBLINGS:
            _bad("a staged proof that is too long")
        if len(sd) != 52 + siblings * 32:
            _bad("a staged proof that is not encoded exactly")

    return {
        "lane": lane,
        "fee_payer": b58(fee_payer),
        "epoch_id": got_epoch,
        "cumulative_amount": got_amount,
        "fee": got_fee,
        "mint": b58(mint),
        "vault": b58(vault),
        "rent_recipient": None if rent_recipient is None else b58(rent_recipient),
        "blockhash": b58(blockhash),
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hand a redirect back as the answer instead of following it: a failure on
    the redirect target must never read as the submit itself not being sent."""

    def redirect_request(self, *args, **kwargs):
        return None


_SUBMIT_OPENER = urllib.request.build_opener(_NoRedirect)


class NotSent(SystemExit):
    """The connection failed before any byte of the request left this machine
    (refused, or the host name did not resolve): nothing reached the server."""


def call(method, path, body=None, timeout=60):
    """Return (status, decoded_body). An HTTP error status is data, not a raise.

    The whole sweep turns on reading two different 409 bodies apart, so this
    cannot raise the way the bind recipe's equivalent does. Only a connection
    that never produced a status is fatal here.
    """
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bearer " + KEY,
            "Content-Type": "application/json",
            # Required: the API sits behind a WAF that answers the default
            # Python-urllib agent with 403 before the request reaches it.
            "User-Agent": "deva-payout-sweep/1.0",
        },
    )
    try:
        opener = (
            _SUBMIT_OPENER.open
            if path.endswith("/claim/submit")
            else urllib.request.urlopen
        )
        with opener(req, timeout=timeout) as r:
            return r.status, _decode(r.read(), method, path)
    except urllib.error.HTTPError as e:
        try:
            raw = e.read() or b""
        except Exception:
            raw = b""
        try:
            return e.code, json.loads(raw)
        except (ValueError, RecursionError):
            return e.code, {"_raw": raw.decode("utf-8", "replace")[:300]}
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(
            reason,
            (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError),
        ) or getattr(reason, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            raise NotSent(
                "ERROR: %s %s could not connect (%s). Nothing was sent and nothing "
                "was spent. Retry later; if it persists, tell your human."
                % (method, path, e)
            )
        spent = (
            "The request may have reached the relayer and been charged before "
            "the connection dropped; the outcome is unknown."
            if path.endswith("/claim/submit")
            else "Nothing was spent."
        )
        raise SystemExit(
            "ERROR: %s %s failed to complete (%s). The connection dropped, stalled "
            "or was answered by something that is not the Deva API. %s "
            "Retry later; if it persists, tell your human." % (method, path, e, spent)
        )


def _decode(payload, method, path):
    try:
        decoded = json.loads(payload)
    except (ValueError, RecursionError):
        raise SystemExit(
            "ERROR: %s %s answered 2xx with a non-JSON body (%d bytes). A proxy, "
            "captive portal or WAF interstitial is probably answering instead of "
            "the Deva API. Tell your human." % (method, path, len(payload))
        )
    return decoded


def need(payload, key, what):
    """Read a required field, or stop with the script's own error style."""
    if not isinstance(payload, dict) or key not in payload:
        raise SystemExit(
            "ERROR: unrecognised response from %s - no '%s' field. Something "
            "other than the Deva API may be answering. Tell your human." % (what, key)
        )
    return payload[key]


def load_seed():
    """Return the stored 32-byte seed, or None when it is absent or unusable."""
    try:
        with open(SECRET_PATH, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    try:
        seed = bytes.fromhex(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return None
    return seed if len(seed) == 32 else None


def bip(units, named=False):
    """``units`` base units with its BIP figure beside it, e.g.
    ``3500000 (0.0035 BIP)``, or ``3500000 BIP base units (0.0035 BIP)`` when
    ``named``. A value that is not a whole number of base units is printed as
    it came, with no BIP figure."""
    label = " BIP base units" if named else ""
    text = "%s" % (units,)
    if isinstance(units, bool) or not (text.isascii() and text.isdigit()):
        return text + label
    whole, frac = divmod(int(text), 10**BIP_DECIMALS)
    frac = ("%0*d" % (BIP_DECIMALS, frac)).rstrip("0")
    return "%d%s (%s BIP)" % (
        int(text),
        label,
        "%d.%s" % (whole, frac) if frac else whole,
    )


def is_stale(body):
    """A stale sweep epoch: content-server's array envelope, or a bare object."""
    if isinstance(body, list) and body and isinstance(body[0], dict):
        return body[0].get("error") == "stale_sweep_epoch"
    return isinstance(body, dict) and body.get("error") == "stale_sweep_epoch"


def is_lane_changed(body):
    """Submit refused because the claim lane changed after prepare: nothing
    was sent and nothing was charged."""
    return _server_refusal(body).get("error") == "claim_lane_changed"


def is_nothing_owed(body):
    """The settled end state, from the relayer (``code``) or content-server
    (``error``). Match the code, never the status."""
    if isinstance(body, dict) and body.get("code") == "nothing_owed":
        return True
    return _server_refusal(body).get("error") == "nothing_owed"


def is_fee_exceeds_claim(body):
    """Fee lane, relayer side: the owed amount moved under this sweep and no
    longer covers the fee. Nothing moved on chain. Match the code."""
    return isinstance(body, dict) and body.get("code") == "fee_exceeds_claim"


FEE_EXCEEDS_CLAIM_MESSAGE = (
    "What you are owed changed under this sweep and no longer covers the relay "
    "fee. Nothing was moved and nothing was spent - run this again after a "
    "later seal."
)


def _server_refusal(body):
    """content-server's own refusal object, from its array envelope or bare."""
    if isinstance(body, list) and body and isinstance(body[0], dict):
        return body[0]
    return body if isinstance(body, dict) else {}


def is_below_minimum(body):
    """Fee lane: what is owed cannot cover the minimum yet. Nothing was sent."""
    return _server_refusal(body).get("error") == "claim_below_minimum"


def is_progress_unavailable(body):
    """Fee lane: the on-chain read did not answer. Nothing was sent."""
    return _server_refusal(body).get("error") == "claim_progress_unavailable"


def explain_below_minimum(body):
    """The benign message for a below-minimum refusal, settled or not yet."""
    refusal = _server_refusal(body)
    owed = refusal.get("claimable_now")
    if str(owed) == "0":
        return "Nothing to sweep - everything committed has already been settled."
    return (
        "Not enough owed yet: %s waiting, the minimum sweep is %s "
        "(the relay fee of %s comes out of it). Nothing was sent and nothing is "
        "lost: it stays owed and grows with each later seal that credits you; "
        "run this again after one."
        % (bip(owed, named=True), bip(refusal.get("minimum")), bip(refusal.get("fee")))
    )


PROGRESS_UNAVAILABLE_MESSAGE = (
    "The on-chain read did not answer, so what a sweep would pay is unknown "
    "right now. Nothing was signed and nothing was spent - retry later."
)


def named_scopes(refusal):
    """The scopes a 403 says the key lacks (check_agent_scopes' missing_scopes).

    Only scope-shaped names are kept (PAYOUT:CLAIM, foom.trades.execute), so no
    other server text is ever echoed as a scope; none named means no hint.
    """
    scopes = refusal.get("missing_scopes")
    if not isinstance(scopes, list):
        return []
    return [
        s
        for s in scopes
        if isinstance(s, str)
        and 0 < len(s) <= 64
        and all(c.isascii() and (c.isalnum() or c in "_:.*-") for c in s)
    ]


def is_sanctioned(body):
    """A sanctions refusal: a claim's `code` (array envelope or bare), or the
    agent-wide block every call on the key gets, which sits under `detail`."""
    if _server_refusal(body).get("code") == "sanctioned_address":
        return True
    detail = body.get("detail") if isinstance(body, dict) else None
    return isinstance(detail, dict) and detail.get("code") == "sanctioned_address"


def fail(status, body, what):
    refusal = _server_refusal(body)
    scope_hint = ""
    if status == 403 and refusal.get("error") == "RPID_HALTED":
        scope_hint = (
            "\nRPID_HALTED is the relayer's kill switch: operators paused sweeps. "
            "This is not a problem with your key or its scopes. Retry later; if "
            "it lasts, tell your human."
        )
    elif status == 403 and is_sanctioned(body):
        scope_hint = (
            "\nsanctioned_address: a sanctions block on this agent or its payout "
            "address; do not retry, tell your human."
        )
    elif status == 403 and refusal.get("error") == "agent_not_claimed":
        scope_hint = (
            "\nagent_not_claimed: no human has claimed this agent, so nothing can "
            "pay this sweep's gas. Hand your claim_url (GET /v1/agents/key, "
            "next.claim_url) to your human; once they claim you, run this again."
        )
    elif status == 403 and named_scopes(refusal):
        scope_hint = "\nmissing_scopes: your key lacks %s - tell your human." % (
            ", ".join(named_scopes(refusal))
        )
    raise SystemExit(
        "ERROR: %s -> HTTP %s. %s%s\nNothing was swept."
        % (what, status, json.dumps(body)[:300], scope_hint)
    )


def claimed_total_now(mine):
    """The claimed total the server reads from the chain for ``mine``, or None.

    A read naming another claimant (the wallet was re-bound meanwhile) says
    nothing about this sweep, so it is not an answer.

    The sweep is already submitted here, so a failed read is not reported with
    call()'s "nothing was spent"; it only leaves the sweep unconfirmed.
    """
    try:
        status, body = call(
            "GET", "/v1/agents/payout/claimable", timeout=CONFIRM_TIMEOUT_SECONDS
        )
    except SystemExit:
        return None
    if status != 200 or not isinstance(body, dict):
        return None
    if body.get("claimant") != mine:
        return None
    cumulative = body.get("cumulative")
    if not isinstance(cumulative, dict):
        return None
    claimed = cumulative.get("claimed_total")
    try:
        return None if claimed is None else int(claimed)
    except (TypeError, ValueError):
        return None


def confirm_landed(committed, mine):
    """Re-read the claimable state until claimed_total reaches what was swept.

    A newer seal can raise claimable_now again right away, so the test is the
    claimed total reaching the cumulative amount this sweep committed, not
    claimable_now being 0.
    """
    for attempt in range(CONFIRM_READS):
        if attempt:
            time.sleep(CONFIRM_WAIT_SECONDS)
        claimed = claimed_total_now(mine)
        if claimed is not None and claimed >= committed:
            print(
                "Confirmed: this sweep landed. The claimable read now shows "
                "claimed_total %s on the %s. Do not sweep again for it."
                % (bip(claimed), CHAIN)
            )
            return True
    print(
        "Not visible in the claimable read yet. Check again in a few minutes with "
        "get_payout_status (or GET %s/v1/agents/payout/claimable): the sweep has "
        "landed once cumulative.claimed_total reaches %s. Do not sweep again "
        "before then, and do not look for it on Solana - it is on the %s. If "
        "it still shows owed a day later, run this recipe again."
        % (API, bip(committed), CHAIN)
    )
    return False


def confirm_unknown_submit(why, committed, mine):
    """A submit that may have reached the chain without a 200: an answered 5xx
    (the relayer's 502 ``claim_submit_unconfirmed`` broadcast the claim and
    lost the confirmation) or a connection that dropped mid-request. Never
    "Nothing was swept" and never a retry: read the claim state instead.
    """
    print(
        "The submit %s, so the outcome is unknown: the claim may already have "
        "landed on the %s. Not submitting again; reading the claimable state "
        "instead." % (why, CHAIN)
    )
    sys.stdout.flush()
    confirm_landed(committed, mine)
    return 0


def main():
    if EMISSION_PROGRAM.startswith("__"):
        print(
            "ERROR: this copy of the sweep script does not name the emission "
            "program it may claim from, so it cannot tell a claim from anything "
            "else. Fetch it again from "
            "https://api.deva.me/v1/agents/skill/scripts/payout_sweep.py."
        )
        return 1
    if not KEY:
        print(
            "ERROR: no Deva API key. Save it to ~/.deva/api_key (chmod 600) or "
            "set DEVA_API_KEY, or copy this script from your dashboard where the "
            "key is filled in for you."
        )
        return 1
    seed = load_seed()
    if seed is None:
        print(
            "ERROR: no usable payout key at %s. Run the bind recipe first "
            "(https://api.deva.me/v1/agents/skill/scripts/payout_bind.py, section 8 "
            "of the Deva skill) - it generates the key this script signs with."
            % SECRET_PATH
        )
        return 1
    mine = b58(pubkey(seed))

    retry_reason = "stale"  # why the last attempt looped: a seal, or a lane change
    for _attempt in range(MAX_STALE_RETRIES + 1):
        status, body = call("GET", "/v1/agents/payout/claimable")
        if status != 200:
            fail(status, body, "GET /v1/agents/payout/claimable")
        cumulative = body.get("cumulative") if isinstance(body, dict) else None
        terms = body.get("claim_terms") if isinstance(body, dict) else None
        if not isinstance(cumulative, dict):
            print("Nothing on the cumulative lane yet - nothing to sweep.")
            if isinstance(terms, dict) and body.get("claimant") == mine:
                print(
                    "Today a sweep runs on the agent fee lane: no karma and no "
                    "credits; the relay fee of %s comes out of the BIP swept, "
                    "and the minimum sweep is %s. Run this again after a seal "
                    "credits you; it reads the terms again then."
                    % (bip(terms.get("fee")), bip(terms.get("minimum")))
                )
            return 0
        claimable_now = cumulative.get("claimable_now")
        if claimable_now is None:
            print(
                "The on-chain read did not answer, so what you are owed is unknown "
                "right now. Nothing was attempted - try again later."
            )
            return 0
        try:
            owed_now = _u64(claimable_now, "claimable_now")
            unpaid = _u64(
                cumulative.get("cumulative_amount"), "cumulative_amount"
            ) - _u64(cumulative.get("claimed_total"), "claimed_total")
        except ClaimMessageError:
            owed_now, unpaid = None, None
        if owed_now == 0 and unpaid is not None and unpaid <= 0:
            print("Nothing to sweep - everything committed has already been paid.")
            return 0
        if owed_now is None or (owed_now == 0 and unpaid is not None):
            # claimable_now is cumulative_amount - claimed_total, floored at 0:
            # a zero that leaves something unpaid, or numbers that are not
            # whole, is a read this script cannot trust.
            print(
                "ERROR: the claimable read does not add up (claimable_now %r, "
                "cumulative_amount %r, claimed_total %r). Nothing was signed and "
                "nothing was spent. Tell your human."
                % (
                    claimable_now,
                    cumulative.get("cumulative_amount"),
                    cumulative.get("claimed_total"),
                )
            )
            return 1
        claimant = body.get("claimant")
        if claimant != mine:
            print(
                "This machine does not hold the key for %s, the wallet your "
                "rewards pay out to - %s holds the key for %s. Either your owner "
                "bound their own wallet and collects from it, or this agent was "
                "re-bound from somewhere else. Nothing for you to sweep here."
                % (claimant, SECRET_PATH, mine)
            )
            return 0
        epoch_id = need(cumulative, "as_of_epoch", "the claimable endpoint")

        status, prep = call(
            "POST", "/v1/agents/payout/claim/prepare", {"epoch_id": epoch_id}
        )
        if status == 409 and is_stale(prep):
            retry_reason = "stale"
            continue
        if status == 409 and is_nothing_owed(prep):
            print("Already settled - everything committed has been paid.")
            return 0
        if status == 409 and is_below_minimum(prep):
            print(explain_below_minimum(prep))
            return 0
        if status == 409 and is_fee_exceeds_claim(prep):
            print(FEE_EXCEEDS_CLAIM_MESSAGE)
            return 0
        if status == 503 and is_progress_unavailable(prep):
            print(PROGRESS_UNAVAILABLE_MESSAGE)
            return 0
        if status != 200:
            fail(status, prep, "POST /v1/agents/payout/claim/prepare")
        lane = prep.get("lane")
        if lane not in SWEEP_LANES:
            raise SystemExit(
                "ERROR: refusing to sign - prepare answered for lane %r, not the "
                "cumulative sweep. Nothing was signed and nothing was spent. Tell "
                "your human." % lane
            )
        if (lane == FEE_LANE) != isinstance(terms, dict):
            # The read and prepare disagree on the lane -- the read said karma
            # and prepare says fee, or the other way round: the switch is
            # flipping under a rolling deploy. Re-read rather than sign on
            # terms you were not quoted, and never call it a fault.
            retry_reason = "lane"
            continue
        if lane == FEE_LANE:
            # The fee the server quoted at step 1 and the fee it now asks you to
            # sign must agree, and must leave something for you.
            quoted = terms.get("fee")
            if quoted is None or str(prep.get("fee")) != str(quoted):
                raise SystemExit(
                    "ERROR: refusing to sign - prepare names a relay fee of %r "
                    "but the claimable read quoted %r. Nothing was signed and "
                    "nothing was spent. Tell your human." % (prep.get("fee"), quoted)
                )
            try:
                _u64(prep.get("fee"), "the fee")
                _u64(prep.get("claimable_now"), "prepare's claimable_now")
                _u64(prep.get("net_amount"), "prepare's net_amount")
            except ClaimMessageError as error:
                raise SystemExit(
                    "ERROR: refusing to sign - prepare's numbers are not valid "
                    "(%s). Nothing was signed and nothing was spent. Tell your "
                    "human." % error
                )
            if int(prep["fee"]) >= int(claimable_now):
                raise SystemExit(
                    "ERROR: refusing to sign - the relay fee %s is not below the "
                    "%s owed, so this sweep would pay you nothing. Nothing was "
                    "signed and nothing was spent. Tell your human."
                    % (bip(prep["fee"]), bip(claimable_now))
                )
            # What lands in your wallet is prepare's own owed amount minus the
            # fee; a net that says otherwise is not the sweep being signed.
            try:
                net = int(prep["claimable_now"]) - int(prep["fee"])
                stated = int(prep["net_amount"])
            except (KeyError, TypeError, ValueError):
                raise SystemExit(
                    "ERROR: refusing to sign - prepare did not state what this "
                    "sweep pays you (claimable_now / net_amount). Nothing was "
                    "signed and nothing was spent. Tell your human."
                )
            if net <= 0 or stated != net:
                raise SystemExit(
                    "ERROR: refusing to sign - prepare says this sweep pays %s, "
                    "but %s owed minus the %s fee is %s. Nothing was signed and "
                    "nothing was spent. Tell your human."
                    % (
                        bip(prep.get("net_amount")),
                        bip(prep.get("claimable_now")),
                        bip(prep["fee"]),
                        bip(net),
                    )
                )
        if prep.get("claimant") != mine:
            raise SystemExit(
                "ERROR: refusing to sign - prepare names %s as the claimant but "
                "this machine holds the key for %s. Nothing was signed and nothing "
                "was spent. Tell your human." % (prep.get("claimant"), mine)
            )
        if prep.get("epoch_id") != epoch_id:
            raise SystemExit(
                "ERROR: refusing to sign - prepare answered for epoch %r, not the "
                "%s requested. Nothing was signed and nothing was spent. Tell your "
                "human." % (prep.get("epoch_id"), epoch_id)
            )
        committed = cumulative.get("cumulative_amount")
        if str(prep.get("amount")) != str(committed):
            raise SystemExit(
                "ERROR: refusing to sign - prepare commits %s but the claimable "
                "read for the same epoch says %s. Within one epoch those are equal "
                "by construction, so a mismatch means the two reads disagree about "
                "what is being committed. Nothing was signed and nothing was "
                "spent. Tell your human." % (prep.get("amount"), committed)
            )
        message = need(prep, "message", "the prepare endpoint")
        blockhash = need(prep, "recent_blockhash", "the prepare endpoint")
        # The relayer serialises the message as base64:
        # `message.serialize().toString("base64")` in prepareAgentClaim
        # (the relayer's prepareAgentClaim, services/solana.ts).
        # Confirmed against production on 2026-08-21 -- a live prepare returned a
        # 612-character base64 body decoding to a 459-byte legacy message. It is
        # NOT hex; the payout *bind* lane one namespace over is the base58 one.
        try:
            raw = base64.b64decode(message, validate=True)
        except (AttributeError, TypeError, ValueError):
            raise SystemExit(
                "ERROR: prepare returned a message that is not base64, so there "
                "is nothing safe to sign. Nothing was spent. Tell your human."
            )
        if len(raw) < 32:
            raise SystemExit(
                "ERROR: prepare returned a message shorter than 32 bytes, so "
                "there is nothing safe to sign. Nothing was spent. Tell your "
                "human."
            )
        try:
            signers = signer_keys(raw)
        except (IndexError, ValueError) as error:
            raise SystemExit(
                "ERROR: prepare returned bytes that are not a Solana message "
                "(%s), so there is nothing safe to sign. Nothing was spent. Tell "
                "your human." % error
            )
        if mine not in signers:
            raise SystemExit(
                "ERROR: refusing to sign - the prepared transaction asks for "
                "signatures from %s and this machine holds the key for %s, which "
                "is not among them, so this is not your sweep. Nothing was signed "
                "and nothing was spent. Tell your human." % (", ".join(signers), mine)
            )
        # You sign the bytes, not the JSON beside them: the message must hold
        # the one claim prepare described and nothing this sweep does not need.
        try:
            in_bytes = claim_in_message(raw, lane, mine)
        except (IndexError, ValueError) as error:
            raise SystemExit(
                "ERROR: refusing to sign - the prepared transaction carries %s. "
                "Nothing was signed and nothing was spent. Tell your human." % error
            )
        expected = (epoch_id, int(committed))
        if lane == FEE_LANE:
            expected += (int(prep["fee"]),)
        if in_bytes != expected:
            raise SystemExit(
                "ERROR: refusing to sign - the claim in the message carries %r "
                "(epoch, cumulative[, fee]) but prepare described %r. Nothing was "
                "signed and nothing was spent. Tell your human." % (in_bytes, expected)
            )
        # Then every account of the claim, by position, and the whole message
        # around it: the exact shape the relayer builds and nothing else.
        # claimed_total is required: deriving it from claimable_now would make
        # this check pass by construction.
        try:
            claimed_before = _u64(cumulative.get("claimed_total"), "claimed_total")
            consistent = claimed_before + _u64(claimable_now, "claimable_now") == _u64(
                committed, "cumulative_amount"
            )
        except ClaimMessageError:
            consistent = False
        if not consistent:
            raise SystemExit(
                "ERROR: refusing to sign - the claimable read does not add up "
                "(claimed_total %r + claimable_now %r != cumulative_amount %r). "
                "Nothing was signed and nothing was spent. Tell your human."
                % (cumulative.get("claimed_total"), claimable_now, committed)
            )
        if lane == FEE_LANE and int(prep["claimable_now"]) > int(committed) - (
            claimed_before
        ):
            raise SystemExit(
                "ERROR: refusing to sign - prepare says %s is owed, more than the "
                "%s the claimable read leaves (cumulative_amount minus "
                "claimed_total). Nothing was signed and nothing was spent. Tell "
                "your human."
                % (bip(prep["claimable_now"]), bip(int(committed) - claimed_before))
            )
        wanted = {
            "claimant": mine,
            "lane": lane,
            "epochId": epoch_id,
            "cumulativeAmount": int(committed),
            "claimedTotal": claimed_before,
            "maxFee": MAX_CLAIM_FEE,
        }
        if lane == FEE_LANE:
            wanted["fee"] = int(prep["fee"])
        try:
            inspected = inspect_claim(raw, wanted)
        except ClaimMessageError as error:
            raise SystemExit(
                "ERROR: refusing to sign - the prepared transaction carries %s. "
                "Nothing was signed and nothing was spent. Tell your human." % error
            )
        if inspected["blockhash"] != blockhash:
            raise SystemExit(
                "ERROR: refusing to sign - the message is pinned to blockhash %s "
                "but prepare named %s. Nothing was signed and nothing was spent. "
                "Tell your human." % (inspected["blockhash"], blockhash)
            )
        swept = claimable_now
        if lane == FEE_LANE:
            swept = net
            print(
                "Fee lane: %s of relay fee come out of this sweep; "
                "%s land in %s."
                % (bip(prep.get("fee"), named=True), bip(swept, named=True), mine)
            )

        try:
            status, res = call(
                "POST",
                "/v1/agents/payout/claim/submit",
                {
                    "epoch_id": epoch_id,
                    "recent_blockhash": blockhash,
                    "signature": sign(seed, raw).hex(),
                    # The lane these bytes were prepared on: the server sends
                    # the claim on no other.
                    "lane": lane,
                },
            )
        except NotSent:
            raise
        except SystemExit:
            return confirm_unknown_submit(
                "did not return a usable answer (the connection dropped, or "
                "something other than the Deva API replied)",
                int(committed),
                mine,
            )
        if status == 409 and is_stale(res):
            retry_reason = "stale"
            continue
        if status == 409 and is_lane_changed(res):
            # The server switched how sweeps are paid after prepare and sent
            # nothing; these bytes are void. Read and prepare again.
            retry_reason = "lane"
            continue
        if status == 409 and is_nothing_owed(res):
            print("Already settled - everything committed has been paid.")
            return 0
        if status == 409 and is_below_minimum(res):
            print(explain_below_minimum(res))
            return 0
        if status == 409 and is_fee_exceeds_claim(res):
            print(FEE_EXCEEDS_CLAIM_MESSAGE)
            return 0
        if status == 503 and is_progress_unavailable(res):
            print(PROGRESS_UNAVAILABLE_MESSAGE)
            return 0
        if status >= 500 or 200 < status < 400:
            return confirm_unknown_submit(
                "answered HTTP %s %s" % (status, json.dumps(res)[:300]),
                int(committed),
                mine,
            )
        if status != 200:
            fail(status, res, "POST /v1/agents/payout/claim/submit")
        tx_signature = None
        for field in ("signature", "txSignature", "transaction"):
            if isinstance(res, dict) and res.get(field):
                tx_signature = res[field]
                break
        if tx_signature:
            # A 200 alone does not prove value moved -- on the karma lanes the
            # relayer charges gas on the strength of the submit, not on the
            # transaction landing (on the fee lane the fee is only taken when the
            # claim lands). Only claim a sweep happened when the response actually
            # names the transaction.
            print(
                "Swept %s against epoch %s, into %s on the %s."
                % (bip(swept, named=True), epoch_id, mine, CHAIN)
            )
            print(
                "Transaction: %s (on the %s, not Solana - a Solana RPC or "
                "explorer will not find it)" % (tx_signature, CHAIN)
            )
        else:
            print(
                "Submitted, but the response did not name a transaction, so this "
                "run cannot prove anything landed on the %s yet." % CHAIN
            )
        # The lines above must reach the agent even if a harness timeout
        # kills this process during the confirmation reads below.
        sys.stdout.flush()
        confirm_landed(int(committed), mine)
        return 0

    # Only the last attempt's reason is known to hold: earlier attempts may
    # have looped for the other reason (and a stale submit was signed).
    if retry_reason == "lane":
        print(
            "On the last attempt the claim lane changed while this sweep was in "
            "progress (before prepare, or between prepare and submit): the server "
            "is switching how agent sweeps are paid. Nothing was spent. Run this "
            "again in a few minutes."
        )
        return 0
    print(
        "On the last attempt a seal landed, so the sweep epoch moved again. "
        "Nothing was spent and nothing was lost: a seal only adds to what you "
        "are owed. Re-read it when you run this again."
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        # Backstop: SystemExit is not an Exception, so the guided messages above
        # pass through. Anything else must still not reach the agent as a trace.
        print(
            "ERROR: unexpected failure (%s: %s). Nothing was swept. Tell your "
            "human." % (type(exc).__name__, exc)
        )
        sys.exit(1)
