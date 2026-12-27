# The open verifier: signed packs and receipts

Last updated: 2026-12-01 (first version)

`egrit-preflight verify` checks, with no network, that a target-record pack or a receipt was signed by a key that
**your own trust roots** list for that kind of record, over exactly the bytes you hold. It holds no private key and
signs nothing.

A signature says who signed a record and that nothing has changed since. It does not say the record is true. A signed
receipt is no more a measurement on hardware than an unsigned one.

## Install

The `verify` command requires 0.3.0 or later and uses the optional `cryptography` package. Version 0.3.0 was
[published](releases/v0.3.0.md) on 4 December 2026. 0.2.1 and earlier have neither the command nor the `verify`
extra.

For qualification, use the approved local 0.3.0 wheel. Replace the example path with the absolute file URI for that wheel:

```sh
python -m pip install 'egrit-preflight[verify] @ file:///absolute/path/egrit_preflight-0.3.0-py3-none-any.whl'
```

Once 0.3.0 is available on PyPI, request that minimum version to avoid installing an older package without the command:

```sh
python -m pip install 'egrit-preflight[verify]>=0.3.0'
```

Without the signature library, `verify` answers `UNVERIFIABLE` (reason `no_verifier`) and exits 1: nothing is called
signed when it cannot be checked. Every other command stays standard library only.

## Commands

```sh
egrit-preflight verify pack my-pack.json --trust-roots trust-roots.json
egrit-preflight verify receipt receipt.json --trust-roots trust-roots.json --json
```

The answer is one of `TRUSTED`, `UNTRUSTED` (with a reason) or `UNVERIFIABLE`. The command exits 0 only for
`TRUSTED`; anything else exits 1, and a file that cannot be read exits 2. For a pack, the format, digest and validity
dates are checked first, as `egrit-preflight pack` does ([target-pack.md](target-pack.md)); a refusal there reads
`pack_<reason>`, for example `pack_expired`.

## The signature field

A signed record carries one field:

```json
"signature": {"alg": "ES256", "key_id": "pack-1", "value": "MEUCIQ..."}
```

| Record | Algorithm | Value | Signed bytes |
|---|---|---|---|
| Target-record pack | `ES256`: ECDSA on P-256 with SHA-256 | The DER signature, unpadded base64url | The pack without `signature` and `content_sha256`, written canonically |
| Receipt | `ed25519` | The 64-byte signature, standard base64 | The receipt without `signature`, written canonically |

**Canonical** means JSON with sorted keys, no spaces, non-ASCII characters escaped, and no NaN or infinity: in Python,
`json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`. It is not RFC 8785; a
signer in another language must produce the same bytes. `1` and `1.0` are different bytes.

The ES256 value is DER, not the raw 64-byte `r || s` of JWS ES256. A JWS library will refuse these signatures. ECDSA
signatures are not unique (two values verify for one message), so identify a record by its id, never by its signature.

One signature has one spelling: a padded base64url value, or an unpadded standard base64 one, is refused.

## Trust roots

A JSON object of key ids to public keys. Each key has exactly one role, and each role exactly one algorithm:

```json
{
  "pack-1": {"role": "pack", "alg": "ES256", "x": "<32 bytes, unpadded base64url>", "y": "<32 bytes, unpadded base64url>"},
  "bundle-1": {"role": "bundle", "alg": "ES256", "x": "...", "y": "..."},
  "receipt-1": {"role": "receipt", "alg": "ed25519", "public_key": "<32 bytes, standard base64>"},
  "pack-0": {"role": "pack", "alg": "ES256", "x": "...", "y": "...", "revoked": true}
}
```

- **Roles.** A `pack` key signs packs, a `receipt` key signs receipts, and a `bundle` key signs policy bundles. A key
  used outside its role is refused, whatever the signature says.
- **Rotation.** Add the new key under a new id before it signs anything, and keep the old one, unrevoked: what it
  signed still verifies.
- **Revocation.** Mark the key `"revoked": true`. Everything it signed then fails, whatever date the record carries,
  because a thief can sign with any date.
- **Offline.** You learn of a revocation only when a new trust-roots file reaches you. A pack's expiry limits how long
  a disconnected machine keeps trusting what a compromised key signed.

Repeated JSON object member names (including inside records or trust-root entries) make an input malformed;
no digest or signature makes such an ambiguous document acceptable.

This version reads the trust-roots file as you give it. It does not check a signature on the file itself, so keep it
where only you can change it.

## Reasons

| Reason | Meaning |
|---|---|
| `not_signed` | The record has no `signature` |
| `malformed_signature` | The signature is not `{"alg", "key_id", "value"}` with text values |
| `wrong_algorithm` | The algorithm is not the one this kind of record is signed with |
| `unknown_key` | The key id is not in the trust roots |
| `malformed_root` | The trust-root entry is not of the shape above |
| `wrong_role` | The key is trusted for another kind of record |
| `revoked` | The key is marked revoked |
| `not_canonical` | The record cannot be written canonically |
| `bad_signature` | The signature does not verify over the record's bytes |
| `no_verifier` | `cryptography` is not installed |
| `malformed_trust_roots` | The trust roots are not an object of key ids to entries |
| `pack_<reason>` | The pack failed a check from [target-pack.md](target-pack.md) before its signature was read |

## Not yet

- A signature on the trust-roots file itself, by an offline root key.
- `image --target` checking a pack's signature. Run `verify pack` first, or pin the file.
- Checking what a receipt says. `verify receipt` checks its signature only, not its fields.
