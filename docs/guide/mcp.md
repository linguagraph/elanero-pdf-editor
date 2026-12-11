# Use Elanero with Claude Desktop

Elanero can work as a tool for an AI assistant. Claude Desktop, on Windows, can read, search and
edit the PDF files you allow it to reach, using Elanero's own engine. Elanero itself makes no
network calls, and its engine runs on your computer. What a tool returns, such as page text, is
passed to Claude Desktop and from there to the AI model you use.

This page explains how to install the Claude Desktop bundle.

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
it appears. A relative path, a network share (`\server\share`) or a placeholder that was not filled in
stops the command with an error.

Two cases change the settings:

- **Microsoft Store version:** Elanero prints its execution alias, `%LOCALAPPDATA%\Microsoft\WindowsApps\Elanero.exe`,
  because the Store's install folder changes with every update. If Elanero warns that the alias is
  missing, turn it on under Settings, then Apps, then Advanced app settings, then App execution aliases.
- **One-file build:** Elanero warns that the one-file build starts more slowly and leaves files in
  `%TEMP%`. The settings still work. The installer is the better choice for a host that starts Elanero
  often.

Elanero itself makes no network calls. The settings only name the program and the folders; when the
host runs Elanero, a tool result such as page text goes to the host and from there to the AI model you
use.
