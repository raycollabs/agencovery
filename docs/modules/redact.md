# Module: redact

Status: the `Redactor` port is not frozen. `RuleRedactor.redact` matches `redact(value) -> (value, findings)`.

## Behavior

1. `redact` walks a dict, a list, text, a number, a bool or None. It returns a new value. It does not change the input.
2. Mode `redact` returns the redacted value and the findings. Mode `refuse` raises `SECRET_FINDING` when there is one finding. Any other mode raises `BAD_ARGUMENT` at construction.
3. A finding is `key:<name>`, `pattern:<kind>` or `known:<n>`. Findings are unique and sorted. A finding holds no secret text.
4. The error detail lists the finding texts. It holds no payload and no secret.
5. The request digest uses the redacted value. Two requests that differ only in a secret value get the same digest after redaction.

## Key names

1. The match is case-insensitive. `_` and `-` are removed before the compare. `API_KEY` matches `api_key`.
2. The default names are `api_key`, `apikey`, `password`, `passwd`, `secret`, `token`, `authorization`, `private_key`, `access_key` and `client_secret`.
3. The default exceptions are `token_count` and `max_tokens`. They are not redacted.
4. A matching key becomes `[REDACTED]`. The rest of the value is not read.

## Text patterns

1. `bearer`: the text after `Bearer ` becomes `[REDACTED]`. The label stays.
2. `private_key_block`: a `BEGIN ... PRIVATE KEY` header becomes `[REDACTED]`.
3. `connection_password`: `scheme://user:password@host` keeps the scheme, the user and the host.
4. `keyword_secret`: a hex or base64 run of 16 or more characters after `password`, `secret`, `token`, `apikey`, `access_key` or `private_key` becomes `[REDACTED]`.
5. `provider_key`: `sk-` plus 20 characters, `AKIA` plus 16 characters, `ghp_` plus 30 characters, or `xoxb-` plus 10 characters.
6. A field named `spec_digest` is not a secret key. A bare SHA-256 hex text is not a provider key. The sentence `100 shares of S-TRADE-CASH for booking B-77` is unchanged.

## Handles and known values

1. `SecretRef` is a frozen handle. The name uses letters, digits, `-` and `_`, up to 64 characters. A bad name raises `BAD_ARGUMENT`.
2. `str(SecretRef("broker-key"))` is `secretref:broker-key`. The redactor keeps the object. It does not resolve it.
3. A known secret value is replaced in text, including inside a longer text. The finding is `known:<n>` where `n` is the 1-based index in the sorted value list.
4. A known value shorter than 6 characters raises `BAD_ARGUMENT` at construction.

## Limits

1. The walk allows 64 nested containers. Level 65 raises `BAD_ARGUMENT` with detail `nesting is too deep`.
2. One call reads at most 1000000 characters of keys and text. One more character raises `BAD_ARGUMENT` with detail `text is too long`.
3. A NUL or a lone surrogate raises `BAD_ARGUMENT`, as the store does.
4. The patterns have no nested quantifiers.
