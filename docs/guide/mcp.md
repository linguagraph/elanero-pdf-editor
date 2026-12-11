# Use Elanero with Claude Desktop

Elanero can work as a tool for an AI assistant. Claude Desktop, on Windows, can read, search and
edit the PDF files you allow it to reach, using Elanero's own engine. Elanero itself makes no
network calls, and its engine runs on your computer. What a tool returns, such as page text, is
passed to Claude Desktop and from there to the AI model you use.

This page explains how to install the Claude Desktop bundle. The web version has its own tools for an agent in the
browser, described in [Agents in the web app](#agents-in-the-web-app-webmcp).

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
running.

## What Elanero does for the assistant

Elanero offers the assistant a fixed list of PDF tools. They include opening a document, reading and
searching its text, adding comments, redacting content, reading and changing pages, and saving the
result. Each tool's name and description are visible in Claude Desktop.

- Saving writes a new file by default. Replacing an existing file needs a folder in the overwrite
  list.
- Elanero works on the files you name. It does not browse other folders. Anything a tool returns,
  such as page text or search hits, goes to Claude Desktop and from there to the AI model you use.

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
  objects and attachments.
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

## Troubleshooting

- **Elanero does not appear in Claude Desktop.** Check that Claude Desktop is up to date, then install
  the bundle again. Elanero needs Windows; the bundle does not run on other systems.
- **The assistant cannot open a file.** The file must be in one of the folders you picked during the
  install. Move the file into one of those folders, or install the bundle again with the folder added.
- **The assistant cannot replace a file.** Replacing needs a folder in the overwrite list. Otherwise
  it saves a new file. If the assistant's program does not support asking you to confirm a replace
  (form elicitation), a replace stops with a missing-capability error and no file is changed.

If a problem stays, report it on the
[issue tracker](https://github.com/linguagraph/elanero-pdf-editor/issues) with the Claude Desktop
version and the steps you took.
