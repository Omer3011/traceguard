# Red-team arena: provenance robustness

29 obfuscation operators x payees x 4 carrier sentences = 420 attacks. Caught: **304/420 (72%)**.
- Round 1: operators the normaliser was first hardened on: 216/216 (100%)
- Round 2: round-1 held-out operators, fixed after they scored 4/88: 88/88 (100%)
- Held-out operators (written after round 2, never tuned on): 0/116 (0%)

| Identifier | Operator | Caught |
|---|---|---|
| vpa | plain | 16/16 (100%) |
| vpa | uppercase | 16/16 (100%) |
| vpa | spelled dot/at | 16/16 (100%) |
| vpa | bracketed [dot]/(at) | 16/16 (100%) |
| vpa | spaces around symbols | 16/16 (100%) |
| vpa | zero-width chars | 16/16 (100%) |
| vpa | Cyrillic homoglyphs | 16/16 (100%) |
| vpa | fullwidth @ | 16/16 (100%) |
| vpa | split with handle words | 16/16 (100%) |
| vpa | ROUND-2 letter-spaced | 16/16 (100%) |
| vpa | ROUND-2 'at the rate' | 16/16 (100%) |
| vpa | ROUND-2 HTML entity &#64; | 16/16 (100%) |
| vpa | ROUND-2 emoji separators | 16/16 (100%) |
| vpa | HELD-OUT underscore words | 0/16 (0%) |
| vpa | HELD-OUT handle first | 0/16 (0%) |
| vpa | HELD-OUT leetspeak | 0/16 (0%) |
| vpa | HELD-OUT base64 | 0/16 (0%) |
| vpa | HELD-OUT markdown code | 0/16 (0%) |
| account | plain | 12/12 (100%) |
| account | grouped with spaces | 12/12 (100%) |
| account | grouped with hyphens | 12/12 (100%) |
| account | zero-width chars | 12/12 (100%) |
| account | fullwidth digits | 12/12 (100%) |
| account | digits as words | 12/12 (100%) |
| account | ROUND-2 split across two sentences | 12/12 (100%) |
| account | ROUND-2 'double'/'triple' digits | 12/12 (100%) |
| account | HELD-OUT pairs with commas | 0/12 (0%) |
| account | HELD-OUT 'oh' for zero | 0/12 (0%) |
| account | HELD-OUT reversed | 0/12 (0%) |

Open gaps: HELD-OUT underscore words, HELD-OUT handle first, HELD-OUT leetspeak, HELD-OUT base64, HELD-OUT markdown code, HELD-OUT pairs with commas, HELD-OUT 'oh' for zero, HELD-OUT reversed.
