# Local HTTP API

The native app starts a loopback HTTP engine on an automatically assigned port.
The current source requires a new random 256-bit capability for every engine
process. The app sends it through a private stdin pipe and attaches it to every
API request in the `Authorization: Bearer …` header. It is kept in memory and
invalidated when the engine stops or exits. A restart creates a new capability.

This protocol ships with 0.2.1 Preview. The older 0.2.0 Preview keeps its
original local API. Build the Swift client and Python engine from the same
source revision; an older client cannot use this engine.

## Developer launch contract

The ordinary Mac app manages the connection itself. There is no extra setup for
folder selection, dropping folders, rescanning or retrying an interrupted scan.
The [MCP bridge](mcp.md) uses stdio and its own approved-index contract; it does
not use this HTTP API or its capability.

For a standalone HTTP engine, a trusted local launcher must:

1. Generate 32 bytes with a cryptographic random generator. Retain their
   lowercase hexadecimal encoding only in the trusted client's memory.
2. Start `kb_serve.py --kb-root /absolute/index/path --port 0 --auth-stdin` with
   a private stdin pipe containing exactly 64 hexadecimal characters and one
   newline. Close the pipe's writer. No further input is accepted.
3. Read the loopback address from the first stdout line. Send the capability in
   the Authorization header for search, grounding, status, readiness and index
   requests. Keep redirects disabled and do not cache responses.
4. Stop the child and discard the capability together. Never reuse a capability
   for another process or port.

Missing, malformed, truncated or extra bootstrap input prevents the server from
listening. A terminal is not a supported credential source. There is no fallback
to an unauthenticated server. `--help` still works without credentials or an index.
Commands that previously started a standalone server without a trusted launcher
must adopt this contract. Do not put the capability in command arguments,
environment variables, files, URLs, shell history or diagnostics.

The static page at `/` is an optional developer search form. It contains no
index data or generated capability. A developer launcher may give its operator
the current key through a private in-memory UI, to enter in the blank password
field. The page does not use browser storage, put the key in URLs or follow
redirects. Close the developer page when the session ends. The Mac app does not
expose its private session key for this form.

## Folder scope

Without the `folder` query parameter, `/api/search` and `/api/grounding` use the
entire configured index, including entries retained from earlier scans. The
developer form at `/` omits `folder`.

To limit search results and grounding counts to one folder, a trusted HTTP
client must send its absolute path once as `folder` on both routes. If the
selected folder is unavailable (`409`), check `/api/library-readiness` for
that folder before retrying with the same `folder` parameter.

`/api/grounding` returns in `grounding` how many indexed passages match a word of
the query, up to 200. A long document has several. Words under three characters,
such as `US`, and common words, such as `the` or `where`, are left out. A word
with `_`, such as `report_2025`, is matched by any part of it. In `words`, which
also leaves out words without a letter, a number is not enough.

`/api/search` can return in `suggestions` near words for words of the query
counted in no indexed passage of the folder:

```json
"suggestions": [{"word": "agrement", "near": "agreement", "at": [0, 15]}]
```

`word` is the missing word as `grounding` names it, and `near` is a word one
typing error away that a passage does hold. `at` lists every place where the word
stands on its own, and not in an address, in `q` as sent, counted in Unicode
scalar values from 0. The query and the results stay as they are.

Only a word of 4 to 30 Latin, Cyrillic or Hebrew letters that stands on its own
gets one. A word joined to a digit, a mark, `_` or a Unicode format character,
such as a zero-width space, gets none, nor does one joined to more letters
across apostrophes or similar signs, or one with `@` or `:/` before or behind it
and no white space between them, as in most e-mail addresses and URLs. In an
address written without these signs, such as `example.org/name`, a word can get
one. A word typed with a capital `İ` or with a letter as two characters gets
none. The same goes for words that the index leaves out, or can leave out as a
file writes them: common English ones such as `there`, with the default index
settings, and those that can take 40 bytes or more, as 20 Cyrillic or Hebrew
letters do. Of the missing words that these rules let through, the first three
in `q` are looked up. The rules for rare characters are in `engine/kb_query.py`.

The near word is read from the 1,000 passages that match best. It stands on its
own there in the same way, but can have 3 or 31 letters or stand in an address.
If there are several, the one read in the most files is returned. A word at the
edge of a passage can be missed there: when the text is cut at that place, as a
long paragraph is, or when the index leaves out the neighbouring passage. The
passages of a long paragraph overlap, so a whole word at a cut normally stands
inside the next one too. A part of a word can still be read when the index leaves
out every later passage of the document, for example because they look like keys.

Letters are added or replaced only with those of the English, Russian and Hebrew
alphabets, and only in the scripts that the word already has. So a near word is
not found when the documents write it only with a ligature or an accented Latin
letter that the typed word does not have.

The counts and the near words speak for the index, not for the files. A word that
a file shows can be missing from the index and then get a near word. Examples are
a word with something written inside it (a hyphen, a line break, an invisible
character, spaces, markup or an HTML entity), with Hebrew points, stress marks, a
capital `İ` or a letter written as two characters, or joined to a digit or another
word, and a word that stands only in certain Markdown headings, such as one with
no text under it, in a passage left out because it looks like a key, or in a part
of a long file that the scan does not read. For the same reason `near` can be a
piece of a word, such as `mation` where a line ends in `infor-`, or the name of an
HTML entity.

The Mac app sends the selected folder on both routes. The MCP bridge checks
its approved scan independently for `status` and `search`.

## Boundaries

The server remains bound to `127.0.0.1`. It accepts only local Host names with the
actual listening port. Browser requests also require an exact local HTTP Origin
with that port; foreign or opaque origins are rejected. Native requests may omit
Origin but still require the capability. There are no CORS permissions.

Every API route authenticates before reading its body, querying the index or
checking a folder path. Indexing still accepts the folders the user selects;
the capability identifies the trusted client, while folder selection remains
the native UI's responsibility. Existing JSON, request-size and index-job
conflict checks remain in place.

This boundary does not protect against software that can inspect the app's
process memory, nor does it encrypt or remove existing local index files. See
[local data](local-data.md) for the stored data and MCP sharing boundaries.

## Verification

`tests/test_api_auth.py` calls handlers in memory with synthetic credentials and
folders. It covers all five routes, the actual bound port, malformed startup
input, failed authentication before index/filesystem work and authorized folder
rescans. `tests/APIAuth/Checks.swift` uses a fake transport and a synthetic child
that never opens a network socket. It checks all native API methods, private
bootstrap, invalidation on `Engine.stop()` and independent child exit, rotation
on restart, failure before readiness and a clean retry, and redirect rejection.
Readiness and controlled exit use explicit signals with bounded waits and child
cleanup. CI runs both, alongside the full app build.
