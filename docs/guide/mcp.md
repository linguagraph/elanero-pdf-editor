# Agent access (MCP)

Elanero can work as a tool for an AI assistant. Claude Desktop, on Windows, can read, search and
edit the PDF files you allow it to reach, using Elanero's own engine. Elanero itself makes no
network calls, and its engine runs on your computer. What a tool returns, such as page text, is
passed to Claude Desktop and from there to the AI model you use.

This page covers how to install the Claude Desktop bundle, the other hosts Elanero supports, the folders an
agent may use, the activity log, live mode, and the tools the web app offers an agent (see
[Agents in the web app](#agents-in-the-web-app-webmcp)).

## What you need

- Windows 10 or 11 (64-bit).
- Claude Desktop, installed and signed in.
- The bundle file `Elanero-<version>-x64.mcpb`, from the
  [Elanero releases page](https://github.com/linguagraph/elanero-pdf-editor/releases).

The bundle contains the whole of Elanero's engine. You do not need to install Elanero itself, and
you do not need Python.

## Install the bundle

1. Download `Elanero-<version>-x64.mcpb` and double-click it. Claude Desktop opens an install dialog.
2. Under **Folders Elanero may open and save in**, pick the folders that hold your PDF files. Elanero
   can only read and write files in the folders you pick here. You can pick more than one.
3. Optionally, under **Folders where Elanero may replace files**, pick folders where Elanero may
   overwrite an existing file. Leave it empty to keep Elanero to new files only.
4. Finish the install. Elanero then appears in Claude Desktop as a tool.

Choose the folders deliberately: anything in them is available to the assistant while Elanero is
running. An image file over 40 million pixels is refused, whether it is added to a page or merged.

## Which copy of Elanero to use

An assistant starts Elanero each time it connects to it. Use one of these copies:

- the Claude Desktop bundle described above,
- Elanero installed with the installer,
- Elanero from the Microsoft Store.

The portable one-file `Elanero.exe` is not supported for agent access. It unpacks itself on every
start, which takes about 5 seconds, and when an assistant stops it, it can leave that unpacked copy
(about 240 MB) in your `%TEMP%` folder. It still works, but use one of the copies above.

Each copy differs in where the program lives:

- **The bundle** (`.mcpb`, for Claude Desktop) is its own copy of Elanero. Store updates do not change
  it, and a new bundle does not change the Store app.
- **The installer** puts Elanero in the folder its dialog offers: your user folder by default, or a
  folder for all users if you choose that. The program path stays the same after an upgrade, so the
  configuration you copied keeps working.
- **The Microsoft Store version** runs with the same file access as the installer, but it is packaged.
  Use the path that `--mcp-config` prints (the execution alias), not a path under
  `C:\Program Files\WindowsApps`.

Limits we know of:

- The Store version refuses folders inside `%LOCALAPPDATA%` or `%APPDATA%` (including `%TEMP%`), and
  folders that contain them, such as your user profile. This is a precaution: Windows may send a Store
  app's writes there to a private copy. We have not verified whether that happens for `%TEMP%`. The
  installer and the one-file build do not refuse them.
- The Store version is a full-trust package, not a sandboxed app. It can reach the folders your user
  account can reach. Through Elanero, an agent is limited to the folders you list on the Agent access
  page.
- The Store version has not been run with Claude Desktop or VS Code. What was checked:
  - **In CI only:** the build job installs the package and starts it through its execution alias from
    a Node host (the way Claude Desktop starts servers). The check lists the tools, opens a sample
    PDF in a folder it allows, saves it, and checks that the process exits with code 0 when its input
    closes. The installed copy from the installer gets the same check. The results are in the CI logs
    of each build, not on this page.
  - **Not run here:** a local test of the package on a developer machine.
- Until you have seen it work for yourself, check that the assistant starts Elanero and that a saved
  file appears in the folder you chose.

## Turning agent access on and choosing folders

Agent access is off until you turn it on. Open **Edit ▸ Preferences…**, choose **Agent access**, and
turn on **Let AI agents use Elanero (MCP)**. Then:

1. Click **Add…** and pick a folder. Agents may open and save files only in the folders listed. The
   list is the only place an agent can reach.
2. To let an agent replace existing files in a folder, tick **May replace files** on that row.
   Leave it unticked to let agents create new files only.
3. Select a folder, then click **Remove** to take it away. You can list at most 32 folders.

A folder must be a full path on this computer, such as `C:\Users\you\Documents\Contracts`. Network
paths (those starting with `\\`) are refused, and the page says why.
Elanero keeps the list in its own settings file. The list is read when the assistant starts Elanero,
so a change applies the next time that assistant starts it.

If the settings file cannot be read, the page says so and shows the defaults (agent access off, no
folders). The file is kept until you change an agent setting. When you click **OK**, a folder that
can no longer be used (for example, one that was edited by hand into a network or relative path) is
removed from the list. When the save succeeds, a message names each folder it removed. If the settings
cannot be saved, the file is left as it was, and the page says so without naming any removal.

## Copying the configuration

**Copy configuration for…** on the same page copies the setting for Claude Desktop, Claude Code or
VS Code. Paste it into that host's MCP settings. The copied setting starts Elanero with agent access
only, and it lists no folders, so the folders you chose on this page are the ones that apply. Elanero
never copies a document, a file name or a password into it. On the one-file `Elanero.exe` build, this page shows a note that this copy is not supported for agent access; copying still works.

## What Elanero does for the assistant

Elanero offers the assistant a fixed list of PDF tools. They include opening a document, reading and
searching its text, adding comments, redacting content, reading and changing pages, and saving the
result. Each tool's name and description are visible in Claude Desktop.

- Saving writes a new file by default. Replacing an existing file needs a folder in the overwrite
  list.
- Elanero works on the files you name. It does not browse other folders. Anything a tool returns,
  such as page text or search hits, goes to Claude Desktop and from there to the AI model you use.
- A list that holds long entries, such as comments or bookmarks with long names, comes back in
  smaller pages. The assistant gets the next page with the `nextCursor` the result returns.
- `merge_files` refuses sources that total more than 1 GiB.

## Agents in the web app (WebMCP)

The web version can offer its tools to an agent that runs in your browser, through the browser's
WebMCP interface. You do not install anything. The agent works on the documents open in the tabs,
and its tools act on those tabs only.

### Browser support

WebMCP is a proposed web standard. The status below is from sources dated 30 November 2026, so it
may be out of date. Check the [Chrome Platform Status](https://chromestatus.com/feature/5117755740913664)
entry before you rely on it.

- **Chrome on desktop:** as of 30 November 2026, Chrome had not released WebMCP. Chrome had run it
  as an origin trial. This version of Elanero does not include an origin-trial token, so in Chrome
  the tools appear only when you turn on the WebMCP testing flag. The flag is listed on the
  `chrome://flags` page: search it for "WebMCP". We have not confirmed its exact name.
- **Other browsers:** we have not confirmed that Edge offers WebMCP, and we found no published plans
  from Firefox or Safari. Expect no tools in these browsers unless they say otherwise.

In a browser without the API, the web app works as usual. It offers no tools and shows no error.

### What an agent can do

- See the open documents: the file name, the page count, whether there are unsaved changes, and which
  tab is active.
- Read a document: page details, text, search results, the outline, comments, redaction marks, page
  objects and attachments. A page with more than 250,000 characters of text is left out of `get_text`
  (an omitted block) and listed in `skipped_pages` by `search`; the other pages are still read.
- Change a document with the same operations the app offers, such as pages, comments, text, images,
  redaction and document cleanup. A long operation shows the app's progress bar, and you can cancel it
  there.
- Undo and redo. These use the document's shared history, the same history as the Undo button, so an
  agent's undo can also reverse a step you made yourself.

### What an agent cannot do on the web

- Open a file or close a tab. You open files, and you decide when to close a tab.
- Save. An agent cannot write a file. You save with the app's Save, and that save is your consent to
  overwrite the file.
- See a page as an image.
- Read form fields, or check whether a save keeps the signatures.
- Use files from your disk by path, such as inserting pages from another file or adding an image file.
- Export files, merge or split documents into files, or run OCR. OCR is off in the web version.

### Asking before a change

Nine tools remove or change content in a way you cannot easily reverse: `annotations_delete`,
`attachments_remove`, `content_delete`, `content_replace_text`, `document_sanitize`, `marks_remove`,
`outline_delete`, `pages_delete` and `redaction_apply`. Before one of these runs, Elanero shows a dialog
titled "An agent wants to change this document". It names the action, the pages and the tab.

- **Allow** runs the change. **Cancel** is the focused button, so pressing Enter cancels.
- Cancel, Escape, or no answer within two minutes refuses the call. A hidden tab cannot show the
  dialog, so its calls are refused too.
- A refused call changes nothing. The agent receives a `USER_DECLINED` reply.

The dialog guards against an agent that only calls tools. It is not a security boundary. An agent that
can click in the page itself could press Allow, so read what the dialog names before you press it.

### Undo

Each change an agent makes shows a notice whose text starts with "Agent:" and names the step, with an
Undo button. One call is one undo step. Changes stay in the tab until you save. If you try to close a
tab with unsaved changes, the browser asks you to confirm.

An agent's undo call takes the newest step in the document's history. It does not check that the step
is the one the agent made, so it can reverse your own last step.

### Privacy

The web version does not send your document to any server while you edit. Its tool results, such as page
text and search results, go to the agent that made the call. From there they go to the AI model that
agent uses, under that assistant's own terms.

Translation is the one outside request in the web version, and it is opt-in. When you translate, the
selected text goes to MyMemory (Translated.net), a third-party service at `api.mymemory.translated.net`.
Elanero shows a notice before it sends anything. See [Translation](translation.md).

## The activity log

Elanero keeps a record of the tool calls an assistant makes, so you can see what it did. Open
**Edit ▸ Preferences…**, choose **Agent access**, and click **Activity log…**. The table lists the
newest calls first, with:

- **Time**: when the call ended, in your local time.
- **Tool**: the tool the assistant called, such as `pages_rotate`.
- **File**: the name of the document the call worked on (only the name, never its folder).
- **Result**: `ok`, or the code of the error the call returned, such as `DECLINED`.
- **Host**: the name of the assistant's app that made the call.

The log never holds a document's text, a search you ran, a page list or a full path. Elanero writes
only the fields above. The log is kept on this computer and nothing sends it anywhere. It is kept for
30 days and at most 5 MB in all; older records are removed. The dialog shows the newest 1,000.

Click **Show folder** to open the folder that holds the log files. Click **Clear log…** to delete
every record; Elanero asks first. Agents keep working after a clear, and new calls are recorded again.
A file that a running assistant still has open can't be deleted; the dialog says how many.

Every call an assistant makes is recorded, including a call Elanero refused. If the log cannot be
written, Elanero stops writing it for that run; the assistant's calls still work.

## Letting an agent edit an open document

You can let the assistant work on a document that is open in Elanero. This works on Windows only,
and only when agent access is on (see [Turning agent access on](#turning-agent-access-on-and-choosing-folders)).

1. Open the document in its own tab. It must be saved to a file, and it must not have a password.
2. Choose **File ▸ Share with Agent**. The status bar shows **Agent connected** with a **Stop**
   button, and the tab's name says it is shared with the agent.
3. Ask the assistant to work on the document. The status bar shows **Agent is editing…** while a
   change runs. Each change appears in the document at once, as if you had made it, and it is
   one undo step.
4. To undo an agent's change, press **Ctrl+Z** in the Elanero window, or use **Edit ▸ Undo**. Your
   own changes are undone the same way, in the order they were made.
5. Choose **Stop** in the status bar, or **File ▸ Stop Sharing with Agent**, to end the share. The
   assistant is told that sharing has stopped, and its later calls on the document are refused.
   Closing the tab also stops the share.

Deleting pages (`pages_delete`) and applying redactions (`redaction_apply`) ask you first. A question
appears in the Elanero window and names the pages or the marks. The window stays usable while it is
open. **Delete** or **Apply** runs the change. **Cancel**, which is the focused button, or Escape
declines it, and the assistant's call changes nothing. If you press **Stop**, or nobody answers within
five minutes, the question closes and the change does not run, even if you press Delete afterwards.

Saving over the document's own file (`save`) and replacing an existing file (`save_as`) ask you
first, in the same way. The question names the file. **Save** or **Replace** writes it; Cancel or
Escape leaves the file as it was.

Some changes are not yet available to the assistant while a document is shared. Do these yourself in
the Elanero window:

- exporting the document or its pages to files. Export from the Elanero window.

The assistant can still make its other changes, such as deleting content or comments, replacing
pages and rotating pages. Each of those can be undone with Ctrl+Z. Tools that open or merge other
files, and tools that take a long time, are not available for a shared document; the assistant
works on the file itself and reports these as not supported.

## Troubleshooting

- **Elanero does not appear in Claude Desktop.** Check that Claude Desktop is up to date, then install
  the bundle again. Elanero needs Windows; the bundle does not run on other systems. The bundle's
  install dialog and Claude Desktop's own steps were not verified in this check. Restart the host
  after any change in Preferences, because the folders are read when the host starts Elanero.
- **The host cannot start Elanero.** Run the command the host uses, or `Elanero.exe --mcp-config
  claude-code` from a terminal, and read the messages it prints on stderr. The server writes its
  messages to stderr only, so they are in the host's own log; where each host keeps that log is To
  confirm. A folder on the command line that breaks a rule ends the server with exit code 2 before it
  answers, and the host then reports that the server did not start. If an allowed folder cannot be
  opened, the server says "An allowed folder could not be opened; check the --allow options." If the
  server crashes, its log says "A crash report was saved to …". Not verified: a host started from a
  window with no terminal, and the exact message each host shows. The message the host shows when it
  cannot find the program is To confirm.
- **The one-file `Elanero.exe` is not supported.** Its settings are followed by the warning "This is
  the portable one-file Elanero.exe, which is not supported for agent access: ...". When the server
  starts from it, stderr also says "Running from the one-file build, which is not supported for agent
  access; see the guide, 'Which copy of Elanero to use'." Use the installed Elanero, the Store version
  or the bundle instead.
- **Every path is refused: agent access is off.** A tool returns `PATH_NOT_ALLOWED` with the reason
  `no_allowed_folders`, and stderr says "Agent access is off in Preferences; every path tool will
  refuse its path." This happens to a config copied from Preferences (`--mcp` alone) while the
  switch is off or no folder is listed. Turn on **Let AI agents use Elanero (MCP)**, add a folder,
  then restart the host. A config that names its folders with `--allow-dir` ignores Preferences.
- **Every path is refused: no folder could be used.** Every folder the server was given was skipped,
  for example a folder on a disconnected drive. The server writes "No allowed folder: every path tool
  will refuse its path." to stderr. Each skipped folder has its own line: "A folder in Preferences was
  skipped: ..." for Preferences, or `--allow-dir: folder '…' does not exist; skipped` on the command
  line. Reconnect the drive or pick a folder that exists, then restart the host.
- **`--allow-dir: an unexpanded placeholder was ignored`.** The host did not fill a `${...}` value, so
  Elanero skipped it. The bundle passes `${user_config.overwrite_directories}` for its replace folders.
  If you picked no replace folder and Claude Desktop leaves the placeholder unfilled, this line appears
  on every start and does no harm. If you did pick one, the host did not fill it: install the bundle
  again and check its folders. Which of the two Claude Desktop does is To confirm.
- **Microsoft Store build: "inside AppData" or "parent of AppData" refusals.** The Store version
  refuses a folder inside `%LOCALAPPDATA%` or `%APPDATA%` (including `%TEMP%`), and a folder that
  contains them. In the Preferences page the folder is not added and the reason is shown as
  "This folder can't be used: inside AppData, which the Microsoft Store version redirects." (or
  "... a parent of AppData, which the Microsoft Store version redirects."). On the command line the
  message is `--allow-dir: a folder is inside AppData, which the Microsoft Store version redirects`.
  Pick a folder such as Documents instead. Whether Windows redirects `%TEMP%` for the Store version
  is not verified.
- **Microsoft Store build: the alias is missing.** The warning "The Elanero execution alias is missing;
  turn it on under ..." is written to stderr by `--mcp-config`, and into Elanero's log by Preferences
  when it copies the configuration. Turn it on under Settings, then Apps, then Advanced app settings,
  then App execution aliases.
- **"allowed folder" messages.** A folder listed in Preferences that can no longer be used is skipped
  when the assistant starts, with a log warning such as "A folder in Preferences was skipped: ...".
  A folder missing now (a disconnected drive, say) is skipped with the reason "the folder does not
  exist". On the command line, a network path, a relative path or an unfilled `${...}` placeholder
  stops `--mcp-config` with an error, such as `--allow-dir: a folder is not an absolute local path`.
  A tool call on a path outside the allowed folders fails with `PATH_NOT_ALLOWED`, "The path is not
  in an allowed folder.", and the `reason` field of the error says why. The reason tokens are
  `outside`, `unc`, `relative`, `short_name`, `link`, `missing_parent`, `reserved_name`, `device`,
  `stream`, `too_long`, `bad_name` and `invalid_char`. Two are easy to fix:
  - `short_name`: the path uses a short 8.3 name such as `PROGRA~1`. Use the full folder name.
  - `link`: the path passes through a junction or a link. Use the real folder instead.
- **The assistant cannot open a file.** The file must be in one of the folders the assistant may use.
  Add the folder where you set it up: in the bundle, install it again with the folder added; with a
  configuration copied from Preferences, add the folder under **Agent access** and restart the host;
  with `--allow-dir` in the configuration, add the folder to that option and restart the host. Two more
  errors can come back when a file is opened:
  - `ENCRYPTED_NOT_SUPPORTED`, "Encrypted PDFs are not supported.": the file is encrypted, even when it
    opens without a password.
  - `TOO_MANY_DOCUMENTS`, "Too many documents are open with unsaved changes.": the server keeps at most
    8 documents open (`--mcp-max-docs`), and it never closes a document with unsaved changes to make
    room. Save one of them, or raise the limit with `--mcp-max-docs` and restart the host. A clean
    document closes after 30 minutes idle (`--mcp-idle-minutes`).
- **The assistant cannot replace a file.** Replacing needs a folder in the overwrite list. Otherwise
  it saves a new file. A replace in a folder that is not on the list fails with
  `OVERWRITE_NOT_ALLOWED`, "Replacing files is not allowed in this folder.". If the assistant's
  program does not support asking you to confirm a replace (form elicitation), the call fails with
  "The client must declare form elicitation for this tool." and no file is changed. Save as a new
  file instead, or use a host that supports the confirmation.
- **A save is refused after a redaction.** The server answers `LEAK_UNRESOLVED`, "A redaction left text
  behind. Undo it before saving.", because text under a redaction mark is still in the document. Undo
  the redaction with Ctrl+Z in the Elanero window, mark the remaining text, apply the redaction again,
  then save.
- **Live mode errors.** These appear when a document is shared with **File ▸ Share with Agent**:
  - `LIVE_UNAVAILABLE`, "No Elanero window is sharing a document with agents.": share the open tab
    with **File ▸ Share with Agent**, then ask the assistant again.
  - `LIVE_ENDED`, "The user stopped sharing the document.": you pressed **Stop** or closed the tab.
    Share the document again to let the assistant continue.
  - `NEEDS_CONFIRMATION`, "Confirm in the Elanero window, then call the tool again with the same
    arguments.": answer the question in the Elanero window, then ask the assistant to repeat the call
    with the same arguments.
- **A long call stops early.** Long tools send progress, but a host may end a call after a fixed
  time. Whether a host does this, and which setting changes the time, is To confirm.
- **The activity log is off for this run.** The server writes "The activity log could not be set up; it
  is off for this run." when its log folder cannot be used. The tools still work, but the calls of this
  run are not recorded. Restart the host after you fix the folder.

If a problem stays, report it on the
[issue tracker](https://github.com/linguagraph/elanero-pdf-editor/issues) with the name and version of
the host (for example Claude Desktop), the Elanero version, which copy you use (the bundle, the
installer or the Microsoft Store version), and the steps you took. Leave out document text; the
messages you copy are enough.

## Other hosts

Elanero can also print the settings for other MCP hosts: Claude Code, VS Code, and Claude Desktop
when you do not want the bundle. Run Elanero from a terminal with the folders you want it to use:

```
"<Elanero folder>\Elanero.exe" --mcp-config claude-code --allow-dir "C:\Users\you\Documents\Contracts"
```

Use `claude-desktop`, `claude-code` or `vscode` as the host name. Elanero prints one JSON document.
Copy the part your host needs:

- **Claude Code:** put the `mcpServers` object in a project's `.mcp.json` file.
- **VS Code:** put the `servers` object in `.vscode/mcp.json`, or in your user `mcp.json`.
- **Claude Desktop:** merge the `mcpServers` object into `%APPDATA%\Claude\claude_desktop_config.json`.
  The bundle above does the same job without editing a file.

A terminal shows the output. If you start Elanero from a window that has no terminal, pipe the output
to the clipboard instead, for example in PowerShell:

```
& "<Elanero folder>\Elanero.exe" --mcp-config vscode --allow-dir "C:\Users\you\Documents\Contracts" | Set-Clipboard
```

Choose the folders deliberately, as in the install steps above. Elanero uses only the folders you
name with `--allow-dir`, and `--allow-overwrite` names the folders where it may replace files. With
no `--allow-dir`, Elanero uses your Documents folder, and the printed JSON shows that folder before you
use it. A folder that does not exist yet is kept in the output with a warning; Elanero skips it until
it appears. A relative path, a network share (`\\server\share`) or a placeholder that was not filled in
stops the command with an error.

Two cases change the settings:

- **Microsoft Store version:** Elanero prints its execution alias, `%LOCALAPPDATA%\Microsoft\WindowsApps\Elanero.exe`,
  because the Store's install folder changes with every update. If Elanero warns that the alias is
  missing, turn it on under Settings, then Apps, then Advanced app settings, then App execution aliases.
  The Store version refuses a folder inside `%LOCALAPPDATA%` or `%APPDATA%` (including `%TEMP%`),
  and a folder that contains them, such as your user profile. This is a precaution: Windows may send
  a Store app's writes there to a private copy, so a saved file might not show up where you and the
  assistant look. Pick a folder such as Documents instead. See
  [Which copy of Elanero to use](#which-copy-of-elanero-to-use).
- **One-file build:** Elanero prints the settings, then a warning on stderr that starts "This is the
  portable one-file Elanero.exe, which is not supported for agent access:". The settings still work,
  but use the installed Elanero or the bundle instead (see
  [Which copy of Elanero to use](#which-copy-of-elanero-to-use)).

Elanero itself makes no network calls. The settings only name the program and the folders; when the
host runs Elanero, a tool result such as page text goes to the host and from there to the AI model you
use.
