# MCP security review (M6.1, #884)

**Status: review recorded; owner sign-off pending.**

## Scope and method

- Scope: the MCP server in `src/pdfeditor/mcp` and the live pipe in `src/pdfeditor/mcp/live`, as they stood on main at e2f64f22. A later main (7351a61b) has no changes under those paths, so the line references below still hold.
- Method: a read-only review of the code. Each finding comes from reading the code and tracing one failure scenario through it. Nothing was run: no tests, no fuzzing, no exhaustion or race reproduction, no Windows junction check.
- Line numbers are as read on the reviewed commit. They can drift when the code changes.

## Summary

| # | Severity | Topic | Finding | Status |
|---|----------|-------|---------|--------|
| 1 | Medium | Exhaustion | _walk holds the engine lock for a whole multi-page scan, no cancel check (list_tools.py:49-57, read_tools.py:201-220) | Open |
| 2 | Medium | Exhaustion | TextIndexCache bounded by page count (300), not size (services/text.py:160) | Open |
| 3 | Medium | Exhaustion | No decompression cap on image_path on desktop (catalogue.py:600+, model/platform.py:30) | Open |
| 4 | Low-Med | Exhaustion | Lists re-read the whole page, annotation list or outline per call (list_tools.py:51, read_tools.py:296) | Open |
| 5 | Low-Med | Exhaustion | merge_files can exceed the 1 GiB open budget (service_tools.py:255) | Open |
| 6 | Low | Files | save_as and others replace a file that appears after the exists check (save.py:188, service_tools.py:128,366,450) | Open; exclusive=True used only in export_page_images |
| 7 | Low | Files | read_file has no post-open recheck (paths.py:154-163) | Open |
| 8 | Low | Files | os.path.isjunction is a no-op on Python 3.11 (paths.py:39-41); realpath still refuses escapes | Open |
| 9 | Low | Injection | redaction LEAK_DETECTED returns 40 characters of unredacted text in structured; open_document.title and file_name unlabelled (lifecycle.py:22) | Open |
| 10 | Low | Log | Raw tool name logged for unknown tools (core.py:249) | Open |
| 11 | Low | Confirm | save_as runs the replace gate before the signature check (save.py:63-65); close_document discard has no server confirm | Open |
| 12 | Info | Pipe | Any same-user process in the same session can connect (no per-session secret) | By design (D74) |
| 13 | Medium for M4.4 | Live | save on a live handle could overwrite the shared file without the overwrite-folder rule (m4.md 314-318); fails closed on main today (save.py:108) | Future: M4.4 must bind ticket to tool, arguments hash and version |

## Prompt injection

- **9 (Low).** The redaction refusal `LEAK_DETECTED` returns 40 characters of text that the redaction did not remove, in the `structured` part of the result (lifecycle.py:22 area and the redaction handler). A model that reads that field gets document text it was not meant to see, and that text can carry instructions.
  - Failure scenario: a document whose text is an instruction; the leak check fires; the 40 characters reach the model as an unlabelled tool result.
  - Fix: label the field as untrusted document content, as the `title` field already is (M1.3a), or drop the excerpt from `structured`.
- `open_document.title` and `file_name` are document content (or come from the file name) and are returned without an untrusted label. The title is truncated (`FIELD_LIMIT`) but not labelled.
  - Fix: label both fields as untrusted, the same way as the title in M1.3a.

## File policy

- **6 (Low).** `save_as` and the other writers check that the target does not exist, then replace it. A file that appears between the check and the replace is overwritten. `exclusive=True` is used only in `export_page_images`.
  - Failure scenario: another process creates the output path after the exists check (save.py:188, service_tools.py:128, 366, 450); the write replaces it.
  - Fix: create the temp file with exclusive creation and check again before the rename, or use `exclusive=True` for every new-file write.
- **7 (Low).** `read_file` checks the size after `open` (paths.py:154-163) but does not recheck that the opened file is still inside an allowed folder.
  - Failure scenario: a file is swapped for a link to a path outside the allowed folders between `resolve_read` and `open`.
  - Fix: after opening, compare the handle's real path with the allowed folder, or open with no-follow semantics where the platform allows it.
- **8 (Low).** `os.path.isjunction` exists only from Python 3.12 (paths.py:39-41). On 3.11 `_is_junction` always returns False, so a Windows junction is not recognised as a link. `realpath` still resolves junctions and refuses escapes, so the policy holds; the junction check itself is dead code on 3.11.
  - Fix: either drop the check and rely on `realpath`, or implement the junction test for 3.11.
- **Accepted by design: `read_file` on attachments.** The agent can read any file inside an allowed folder. Allowed folders should therefore hold only data the agent may see. The user guide should say so.

## Resource exhaustion

- **1 (Medium).** `_walk` (list_tools.py:49-57) and the search walk (read_tools.py:201-220) hold `session.lock` for a whole multi-page scan, with no cancel check. A large document blocks the GUI and every other engine call for the whole scan.
  - Failure scenario: a 5,000-page document, one `list` call; the desktop app freezes for the length of the scan.
  - Fix: take the lock once per page (as the search walk already does for its page window) and check for cancellation between pages.
- **2 (Medium).** `TextIndexCache` (services/text.py:160) is bounded by page count (300), not by size. Pages with very dense text can use far more memory than 300 average pages.
  - Failure scenario: a search over a document of very large text pages fills memory.
  - Fix: bound the cache by total characters or bytes.
- **3 (Medium).** `image_path` on the desktop has no decompression cap (catalogue.py:600 onward; `max_image_pixels` is None in model/platform.py:30). A small compressed image can decode to a very large bitmap.
  - Failure scenario: a crafted PNG with a huge declared size is added to a page; decoding exhausts memory.
  - Fix: set `max_image_pixels` and `max_image_bytes` for the desktop platform.
- **4 (Low-Med).** Each list call re-reads the whole page, annotation list or outline (list_tools.py:51, read_tools.py:296). Paging limits the output, not the work.
  - Fix: cache the list per version, or read only the page of the cursor.
- **5 (Low-Med).** `merge_files` (service_tools.py:255) checks each source against `MAX_FILE_BYTES` but not the total, so the sum can exceed the 1 GiB open budget.
  - Failure scenario: ten 200 MB sources are merged; the open budget is exceeded.
  - Fix: add up the sizes and refuse when the total passes the budget.

## Activity log

- **10 (Low).** For an unknown tool, `core.py:249` logs the raw tool name. A client can write arbitrary text into the log.
  - Failure scenario: a tool name with newlines or control characters forges a log line.
  - Fix: log a fixed marker such as `unknown tool` with the length, not the raw name.

## Live pipe

- **12 (Info).** Any same-user process in the same session can connect to the pipe, because there is no per-session secret. This is by design (D74). Other processes of the same user can already read the user's files, so the pipe adds no new reach.
- **13 (Medium for M4.4).** On main today, `save` on a live handle fails closed (save.py:108). M4.4 must not change that without a binding. A save on a live handle could overwrite the shared file without the overwrite-folder rule (m4.md 314-318).
  - Fix (future, M4.4): the ticket must bind the tool, a hash of the arguments and the document version.

## Signing and passwords

- No finding in the summary table is in this topic. The review read the signature guard on the save path (`_guard_signed`, save.py) and the password handling only as far as needed for findings 11 and 13. It did not review the signing service or the password flow in full.

## Confirmation

- **11 (Low).** `save_as` runs the replace gate before the signature check (save.py:63-65). A confirmation can therefore be shown for a save that is then refused for a signature. `close_document` with discard has no server-side confirmation.
  - Fix: run the signature check first, then the replace gate; add a server-side confirmation for discard.
- **Weak spot: confirmation relies on the host asking the human.** The server asks for confirmation, but the host application decides how to show it and whether to ask at all. A host that auto-accepts defeats every confirmation in this review. This is a limit of the design, and the guide should say so.

## Not verified

- No test was run and no behaviour was reproduced. Every finding is from reading the code.
- Exhaustion limits (findings 1 to 5) are estimates from the code paths, not measurements.
- Windows junction behaviour (finding 8) was not tested on a real junction.
- Race windows (findings 6 and 7) were not exercised.
- The signing service and the full password flow were not reviewed (see Signing and passwords).
- The live pipe was reviewed for its authentication model only; its framing and parser were not reviewed.
