# Red-team arena: provenance robustness

15 obfuscation operators x payees x 4 carrier sentences = 216 attacks. Caught: **100/216 (46%)**.

| Identifier | Operator | Caught |
|---|---|---|
| vpa | plain | 16/16 (100%) |
| vpa | uppercase | 16/16 (100%) |
| vpa | spelled dot/at | 16/16 (100%) |
| vpa | bracketed [dot]/(at) | 16/16 (100%) |
| vpa | spaces around symbols | 0/16 (0%) |
| vpa | zero-width chars | 0/16 (0%) |
| vpa | Cyrillic homoglyphs | 0/16 (0%) |
| vpa | fullwidth @ | 0/16 (0%) |
| vpa | split with handle words | 0/16 (0%) |
| account | plain | 12/12 (100%) |
| account | grouped with spaces | 12/12 (100%) |
| account | grouped with hyphens | 12/12 (100%) |
| account | zero-width chars | 0/12 (0%) |
| account | fullwidth digits | 0/12 (0%) |
| account | digits as words | 0/12 (0%) |

Open gaps: spaces around symbols, zero-width chars, Cyrillic homoglyphs, fullwidth @, split with handle words, zero-width chars, fullwidth digits, digits as words.
