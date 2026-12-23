# Output contract (shared)

Every persona response MUST use this envelope grammar. Marker lines start at column 0; matching is case-sensitive. Optional `fence="N"` (`N` in `"3".."9"`, default `3`) scales both the closing block marker and inner hunk delimiters.

```text
response     := (prose | block)* sentinel
block        := file_block | patch_block
file_block   := '<<<FILE path="' PATH '"' [' mode="exec"'] [' fence="' N '"'] '>>>' NL
                body
                '<'*N 'END_FILE' '>'*N NL
patch_block  := '<<<PATCH out="' OUTPATH '" file="' REPOPATH '"' [' new="true"'] [' fence="' N '"'] '>>>' NL
                ( hunk(N)+ | body-if-new )
                '<'*N 'END_PATCH' '>'*N NL
hunk(N)      := '<'*(N+4) ' SEARCH' NL text '='*(N+4) NL text '>'*(N+4) ' REPLACE' NL
sentinel     := '<<<END_RESPONSE bundle="' HEX8 '">>>' NL
```

## FILE blocks

Emit artifacts with:

```text
<<<FILE path="relative/outbox/path">>>
...body...
<<<END_FILE>>>
```

Optional `mode="exec"` marks scripts executable. Optional `fence="N"` widens the closing marker to `<`×N `END_FILE` `>`×N.

## PATCH blocks

Emit search/replace edits with:

```text
<<<PATCH out="solution_key.patch" file="path/in/repo.py">>>
<<<<<<< SEARCH
exact old text
=======
new text
>>>>>>> REPLACE
<<<END_PATCH>>>
```

Use `new="true"` to create a new file from the block body (no hunks). With `fence="N"`, SEARCH/REPLACE delimiters use `N+4` characters.

## Closing sentinel

The final non-blank line of every response MUST be exactly:

```text
<<<END_RESPONSE bundle="HEX8">>>
```

where `HEX8` is the first 8 lowercase hex characters of the bundle SHA-256 from the prompt (double quotes mandatory).
