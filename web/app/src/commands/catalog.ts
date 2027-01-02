// The web app's commands, groups and app menu (W1.6 sections 2 and 6). Ids are the desktop's
// action ids, so the shared shortcut table applies to them. WEB_ONLY_IDS lists the commands the
// desktop does not have; the test checks that every other id is in the shared table. Keep this
// file to declarations: enabled rules and labels only, no PDF logic and no RPC.
import type { MessageId } from '../i18n/en';
import type { IconName } from '../theme/icons.generated';
import {
  ALWAYS,
  CAN_EDIT_CONTENT,
  CAN_GO_BACK,
  CAN_GO_FORWARD,
  CAN_DELETE_PAGES,
  CAN_INSERT_PAGES,
  CAN_REDO,
  CAN_UNDO,
  PAGES_SELECTED,
  CAN_ZOOM_IN,
  CAN_ZOOM_OUT,
  createRegistry,
  CAN_APPLY_REDACTIONS,
  HAS_RECENT,
  SINGLE_IMAGE,
  HAS_COMMENT_SELECTION,
  NEEDS_DOCUMENT,
  NOT_FIRST_PAGE,
  NOT_LAST_PAGE,
  type CommandDef,
  type Enabled,
  type GroupDef,
  type Registry,
} from './registry';

// Commands that web-only (the desktop has no such id). Everything else must be in the table.
export const WEB_ONLY_IDS: ReadonlySet<string> = new Set([
  'extract-image',
  'mark-text',
  'whats-different',
  'install-app',
  'open-recent',
  // The web's export and import dialogs are not in the shared table. The Comments panel's Import and
  // Export buttons open the same dialogs (W7.1b), so the ids stay web-only.
  'export-comments',
  'import-comments',
  'translate-selection',
  // Clear marks has no desktop id of its own: the desktop's mark tool has no clear-all command.
  'clear-redaction-marks',
]);

// Desktop commands the web does not offer (W4.3b): New Window and Exit have no meaning in a browser
// tab, and New Document (#1122) has no web version yet (a follow-up issue).
// tab. They stay in the shared table, so the desktop keeps them, but they are not registry
// commands, so they have no ribbon, menu, palette or shortcut entry. A test checks this.
export const DROPPED_IDS: ReadonlySet<string> = new Set(['new-document', 'new-window', 'exit']);

// Desktop commands the web does not offer yet (the Reading group): the desktop rotates the view,
// but the web cannot rotate it yet, so Rotate View would do nothing here. They stay in the shared
// table, and they are not registry commands until the web can rotate the view (docs/guide/web.md).
export const DEFERRED_IDS: ReadonlySet<string> = new Set([
  'rotate-view-counterclockwise',
  'rotate-view-clockwise',
]);

export const GROUPS: readonly GroupDef[] = [
  { id: 'home.file', tab: 'home', labelId: 'ribbon.group.home.file' },
  { id: 'home.history', tab: 'home', labelId: 'ribbon.group.home.history' },
  { id: 'home.tools', tab: 'home', labelId: 'ribbon.group.home.tools' },
  { id: 'home.search', tab: 'home', labelId: 'ribbon.group.home.search' },
  { id: 'home.navigate', tab: 'home', labelId: 'ribbon.group.home.navigate' },
  { id: 'edit.edit', tab: 'edit', labelId: 'ribbon.group.edit.edit' },
  { id: 'edit.add', tab: 'edit', labelId: 'ribbon.group.edit.add' },
  { id: 'edit.shapes', tab: 'edit', labelId: 'ribbon.group.edit.shapes' },
  { id: 'edit.objects', tab: 'edit', labelId: 'ribbon.group.edit.objects' },
  { id: 'organize.organize', tab: 'organize', labelId: 'ribbon.group.organize.organize' },
  { id: 'organize.pages', tab: 'organize', labelId: 'ribbon.group.organize.pages' },
  { id: 'organize.assemble', tab: 'organize', labelId: 'ribbon.group.organize.assemble' },
  { id: 'organize.setup', tab: 'organize', labelId: 'ribbon.group.organize.setup' },
  { id: 'organize.marks', tab: 'organize', labelId: 'ribbon.group.organize.marks' },
  { id: 'protect.redact', tab: 'protect', labelId: 'ribbon.group.protect.redact' },
  { id: 'protect.cleanup', tab: 'protect', labelId: 'ribbon.group.protect.cleanup' },
  { id: 'protect.security', tab: 'protect', labelId: 'ribbon.group.protect.security' },
  { id: 'protect.sign', tab: 'protect', labelId: 'ribbon.group.protect.sign' },
  { id: 'comment.markup', tab: 'comment', labelId: 'ribbon.group.comment.markup' },
  { id: 'comment.comments', tab: 'comment', labelId: 'ribbon.group.comment.comments' },
  { id: 'comment.drawing', tab: 'comment', labelId: 'ribbon.group.comment.drawing' },
  { id: 'comment.manage', tab: 'comment', labelId: 'ribbon.group.comment.manage' },
  { id: 'view.zoom', tab: 'view', labelId: 'ribbon.group.view.zoom' },
  { id: 'view.display', tab: 'view', labelId: 'ribbon.group.view.display' },
  { id: 'view.reading', tab: 'view', labelId: 'ribbon.group.view.reading' },
  { id: 'tools.ocr', tab: 'tools', labelId: 'ribbon.group.tools.ocr' },
  { id: 'tools.export', tab: 'tools', labelId: 'ribbon.group.tools.export' },
  { id: 'tools.create', tab: 'tools', labelId: 'ribbon.group.tools.create' },
  { id: 'tools.optimize', tab: 'tools', labelId: 'ribbon.group.tools.optimize' },
  { id: 'tools.compare', tab: 'tools', labelId: 'ribbon.group.tools.compare' },
  { id: 'tools.standards', tab: 'tools', labelId: 'ribbon.group.tools.standards' },
  // App-menu-only groups: no ribbon tab.
  { id: 'app.file', tab: null, labelId: 'ribbon.group.app.file' },
  { id: 'app.settings', tab: null, labelId: 'ribbon.group.app.settings' },
  { id: 'app.help', tab: null, labelId: 'ribbon.group.app.help' },
  { id: 'app.ribbon', tab: null, labelId: 'ribbon.group.app.ribbon' },
];

// Adds search aliases to a declared command (W4.3b D3). A keyword only widens what the palette
// finds; the desktop has none.
function aliased(def: CommandDef, keywordsId: MessageId): CommandDef {
  return { ...def, keywordsId };
}

// A command with no document needed (or its own rule) takes the enabled rule as `enabled`.
function cmd(
  id: string,
  labelId: MessageId,
  group: string,
  enabled: Enabled = NEEDS_DOCUMENT,
  capability?: CommandDef['capability'],
): CommandDef {
  return capability === undefined
    ? { id, labelId, group, enabled }
    : { id, labelId, group, enabled, capability };
}

// Commands that work with no document open.
const OPEN_ANYTIME = ALWAYS;

// Replace Image needs the Edit tool's content edit and exactly one picture selected.
const REPLACE_IMAGE: Enabled = (state) => CAN_EDIT_CONTENT(state) ?? SINGLE_IMAGE(state);

// Icons for the commands the shared table gives no icon: the web-only ids and the desktop commands
// with none. Each name is checked against the bundled set when the registry is built.
const ICON_OVERRIDES: Readonly<Record<string, IconName>> = {
  'about-elanero': 'info',
  'compact-ribbon': 'panel-top',
  help: 'circle-help',
  'keyboard-shortcuts': 'list-checks',
  preferences: 'settings-2',
  'save-as': 'save',
  'extract-image': 'image-down',
  'mark-text': 'text-search',
  'clear-redaction-marks': 'eraser',
  'translate-selection': 'languages',
  'whats-different': 'info',
  'install-app': 'upload',
  'open-recent': 'folder-open',
  'export-comments': 'file-output',
  'import-comments': 'file-input',
  'go-to-page': 'text-cursor-input',
  copy: 'copy',
  'select-all': 'scan-text',
  'find-next': 'chevron-down',
  'find-previous': 'chevron-up',
};

const DECLARED_COMMANDS: readonly CommandDef[] = [
  // Home
  cmd('open', 'command.open.label', 'home.file', OPEN_ANYTIME),
  cmd('save', 'command.save.label', 'home.file'),
  cmd('print', 'command.print.label', 'home.file'),
  aliased(
    cmd('document-properties', 'command.document-properties.label', 'home.file'),
    'command.document-properties.keywords',
  ),
  cmd('undo', 'command.undo.label', 'home.history', CAN_UNDO),
  cmd('redo', 'command.redo.label', 'home.history', CAN_REDO),
  {
    ...cmd('select-tool', 'command.select-tool.label', 'home.tools'),
    checked: (state) => state.viewTool === 'select',
  },
  {
    ...cmd('hand-tool', 'command.hand-tool.label', 'home.tools'),
    checked: (state) => state.viewTool === 'hand',
  },
  aliased(cmd('find', 'command.find.label', 'home.search'), 'command.find.keywords'),
  // F3 and Shift+F3 step through the hits of the last search (W5.4 S5); the keys are the shared table's.
  cmd('find-next', 'command.find-next.label', 'home.search'),
  cmd('find-previous', 'command.find-previous.label', 'home.search'),
  cmd('back', 'command.back.label', 'home.navigate', CAN_GO_BACK),
  cmd('forward', 'command.forward.label', 'home.navigate', CAN_GO_FORWARD),
  cmd('previous-page', 'command.previous-page.label', 'home.navigate', NOT_FIRST_PAGE),
  cmd('next-page', 'command.next-page.label', 'home.navigate', NOT_LAST_PAGE),
  // Alt+G (web override, W4.3b): focuses the status bar's page field.
  cmd('go-to-page', 'command.go-to-page.label', 'home.navigate'),
  // Copy and Select All work on the page text (W5.4 S4): the text of the selection, or of the page.
  cmd('copy', 'command.copy.label', 'home.tools'),
  cmd('select-all', 'command.select-all.label', 'home.tools'),

  // Edit
  {
    ...cmd('edit-text-images', 'command.edit-text-images.label', 'edit.edit', CAN_EDIT_CONTENT),
    checked: (state) => state.viewTool === 'edit',
  },
  // Add Text (W6.8a 8a-2) turns the Add Text tool on; it is checked while the tool is on.
  {
    ...cmd('add-text', 'command.add-text.label', 'edit.add', CAN_EDIT_CONTENT),
    checked: (state) => state.viewTool === 'add-text',
  },
  // Add Image (W6.7b slice 2a) picks a file, then places it with the Image tool, which is checked
  // while it is on.
  {
    ...cmd('add-image', 'command.add-image.label', 'edit.add', CAN_EDIT_CONTENT),
    checked: (state) => state.viewTool === 'image',
  },
  // The shape tools (W6.7b) are toggles: the one that is on is checked, and a second press returns
  // to Select.
  {
    ...cmd('add-rectangle', 'command.add-rectangle.label', 'edit.shapes', CAN_EDIT_CONTENT),
    checked: (state) => state.viewTool === 'shape-rectangle',
  },
  {
    ...cmd('add-ellipse', 'command.add-ellipse.label', 'edit.shapes', CAN_EDIT_CONTENT),
    checked: (state) => state.viewTool === 'shape-ellipse',
  },
  {
    ...cmd('add-line', 'command.add-line.label', 'edit.shapes', CAN_EDIT_CONTENT),
    checked: (state) => state.viewTool === 'shape-line',
  },
  // Shape Style (W6.7b slice 3a) sets the outline, fill and width of the shapes drawn next. It is
  // a dialog, not a tool, so it is never checked.
  cmd('shape-style', 'command.shape-style.label', 'edit.shapes', CAN_EDIT_CONTENT),
  cmd('replace-image', 'command.replace-image.label', 'edit.objects', REPLACE_IMAGE),
  cmd('extract-image', 'command.extract-image.label', 'edit.objects', SINGLE_IMAGE),
  cmd(
    'delete-selected-objects',
    'command.delete-selected-objects.label',
    'edit.objects',
    CAN_EDIT_CONTENT,
  ),

  // Organize
  cmd('organize-pages', 'command.organize-pages.label', 'organize.organize'),
  // The page commands run the organizer panel's own actions (issue 736); their rules mirror its buttons.
  cmd('insert-pages', 'command.insert-pages.label', 'organize.pages', CAN_INSERT_PAGES),
  aliased(
    cmd('delete-pages', 'command.delete-pages.label', 'organize.pages', CAN_DELETE_PAGES),
    'command.delete-pages.keywords',
  ),
  cmd('duplicate-pages', 'command.duplicate-pages.label', 'organize.pages', PAGES_SELECTED),
  cmd('rotate-pages-left', 'command.rotate-pages-left.label', 'organize.pages', PAGES_SELECTED),
  cmd('rotate-pages-right', 'command.rotate-pages-right.label', 'organize.pages', PAGES_SELECTED),
  cmd('extract-pages', 'command.extract-pages.label', 'organize.assemble', PAGES_SELECTED),
  cmd('replace-pages', 'command.replace-pages.label', 'organize.assemble', PAGES_SELECTED),
  aliased(
    cmd('split-document', 'command.split-document.label', 'organize.assemble'),
    'command.split-document.keywords',
  ),
  aliased(
    cmd(
      'combine-files-into-pdf',
      'command.combine-files-into-pdf.label',
      'organize.assemble',
      OPEN_ANYTIME,
    ),
    'command.combine-files-into-pdf.keywords',
  ),
  cmd('crop-pages', 'command.crop-pages.label', 'organize.setup'),
  cmd('page-labels', 'command.page-labels.label', 'organize.setup'),
  cmd('add-header-footer', 'command.add-header-footer.label', 'organize.marks'),
  cmd('add-bates-numbers', 'command.add-bates-numbers.label', 'organize.marks'),
  cmd('add-watermark', 'command.add-watermark.label', 'organize.marks'),
  cmd('add-background', 'command.add-background.label', 'organize.marks'),

  // Protect
  aliased(
    {
      ...cmd('redact', 'command.redact.label', 'protect.redact'),
      checked: (state) => state.redacting,
    },
    'command.redact.keywords',
  ),
  cmd('mark-text', 'command.mark-text.label', 'protect.redact'),
  cmd('translate-selection', 'command.translate-selection.label', 'home.tools', NEEDS_DOCUMENT),
  cmd('mark-whole-pages', 'command.mark-whole-pages.label', 'protect.redact'),
  cmd('redaction-properties', 'command.redaction-properties.label', 'protect.redact', ALWAYS),
  cmd('apply-redactions', 'command.apply-redactions.label', 'protect.redact', CAN_APPLY_REDACTIONS),
  // Clears every mark on the document, as the Comment strip's Clear button did (no confirmation).
  cmd(
    'clear-redaction-marks',
    'command.clear-redaction-marks.label',
    'protect.redact',
    CAN_APPLY_REDACTIONS,
  ),
  aliased(
    cmd('sanitize-document', 'command.sanitize-document.label', 'protect.cleanup'),
    'command.sanitize-document.keywords',
  ),
  aliased(
    cmd('encrypt-with-password', 'command.encrypt-with-password.label', 'protect.security'),
    'command.encrypt-with-password.keywords',
  ),
  aliased(
    cmd('remove-security', 'command.remove-security.label', 'protect.security'),
    'command.remove-security.keywords',
  ),
  cmd(
    'place-signature',
    'command.place-signature.label',
    'protect.sign',
    NEEDS_DOCUMENT,
    'signing',
  ),
  cmd('sign-document', 'command.sign-document.label', 'protect.sign', NEEDS_DOCUMENT, 'signing'),
  cmd(
    'request-signatures',
    'command.request-signatures.label',
    'protect.sign',
    NEEDS_DOCUMENT,
    'signing',
  ),

  // Comment
  // The three comment tools (W7.1a) are toggles: each is pressed while it is the tool on.
  {
    ...cmd('highlight', 'command.highlight.label', 'comment.markup'),
    checked: (state) => state.commentTool === 'highlight',
  },
  cmd('underline', 'command.underline.label', 'comment.markup'),
  cmd('strikethrough', 'command.strikethrough.label', 'comment.markup'),
  cmd('squiggly', 'command.squiggly.label', 'comment.markup'),
  {
    ...cmd('sticky-note', 'command.sticky-note.label', 'comment.comments'),
    checked: (state) => state.commentTool === 'note',
  },
  {
    ...cmd('text-box', 'command.text-box.label', 'comment.comments'),
    checked: (state) => state.commentTool === 'textbox',
  },
  {
    ...cmd('callout', 'command.callout.label', 'comment.comments'),
    checked: (state) => state.commentTool === 'callout',
  },
  {
    ...cmd('stamp', 'command.stamp.label', 'comment.comments'),
    checked: (state) => state.commentTool === 'stamp',
  },
  {
    ...cmd('attach-file', 'command.attach-file.label', 'comment.comments'),
    checked: (state) => state.commentTool === 'attach',
  },
  {
    ...cmd('rectangle', 'command.rectangle.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'rectangle',
  },
  {
    ...cmd('oval', 'command.oval.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'oval',
  },
  {
    ...cmd('line', 'command.line.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'line',
  },
  {
    ...cmd('arrow', 'command.arrow.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'arrow',
  },
  {
    ...cmd('polygon', 'command.polygon.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'polygon',
  },
  {
    ...cmd('polyline', 'command.polyline.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'polyline',
  },
  {
    ...cmd('pen', 'command.pen.label', 'comment.drawing'),
    checked: (state) => state.commentTool === 'pen',
  },
  cmd('comments-list', 'command.comments-list.label', 'comment.manage'),
  cmd('delete-comment', 'command.delete-comment.label', 'comment.manage', HAS_COMMENT_SELECTION),
  cmd('flatten-all-comments', 'command.flatten-all-comments.label', 'comment.manage'),
  cmd('export-comments', 'command.export-comments.label', 'comment.manage'),
  cmd('import-comments', 'command.import-comments.label', 'comment.manage'),

  // View
  cmd('zoom-out', 'command.zoom-out.label', 'view.zoom', CAN_ZOOM_OUT),
  cmd('zoom-in', 'command.zoom-in.label', 'view.zoom', CAN_ZOOM_IN),
  cmd('fit-width', 'command.fit-width.label', 'view.zoom'),
  cmd('fit-page', 'command.fit-page.label', 'view.zoom'),
  cmd('actual-size', 'command.actual-size.label', 'view.zoom'),
  {
    ...cmd('single-page', 'command.single-page.label', 'view.display'),
    checked: (state) => state.view?.layout === 'single',
  },
  // The page layouts are toggles (W1.6 section 9): the one the view is in shows as pressed.
  {
    ...cmd('single-page-continuous', 'command.single-page-continuous.label', 'view.display'),
    checked: (state) => state.view?.layout === 'continuous',
  },
  {
    ...cmd('two-up-continuous', 'command.two-up-continuous.label', 'view.display'),
    checked: (state) => state.view?.layout === 'twoPage' && !state.view.firstAlone,
  },
  {
    ...cmd('two-up-with-cover-page', 'command.two-up-with-cover-page.label', 'view.display'),
    checked: (state) => state.view?.layout === 'twoPage' && state.view.firstAlone,
  },
  {
    ...cmd('night-reading', 'command.night-reading.label', 'view.reading'),
    checked: (state) => state.view?.night === true,
  },

  // Tools
  cmd('recognize-text-ocr', 'command.recognize-text-ocr.label', 'tools.ocr', NEEDS_DOCUMENT, 'ocr'),
  cmd('batch-ocr', 'command.batch-ocr.label', 'tools.ocr', OPEN_ANYTIME, 'ocr'),
  cmd('export-pdf', 'command.export-pdf.label', 'tools.export'),
  cmd('extract-images', 'command.extract-images.label', 'tools.export'),
  cmd('extract-fonts', 'command.extract-fonts.label', 'tools.export'),
  cmd(
    'create-pdf-from-office-file',
    'command.create-pdf-from-office-file.label',
    'tools.create',
    OPEN_ANYTIME,
    'office_import',
  ),
  aliased(
    cmd('reduce-file-size', 'command.reduce-file-size.label', 'tools.optimize'),
    'command.reduce-file-size.keywords',
  ),
  cmd('space-usage', 'command.space-usage.label', 'tools.optimize'),
  cmd('compare-files', 'command.compare-files.label', 'tools.compare'),
  cmd(
    'pdf-a-preflight',
    'command.pdf-a-preflight.label',
    'tools.standards',
    NEEDS_DOCUMENT,
    'pdfa',
  ),
  cmd('save-as-pdf-a', 'command.save-as-pdf-a.label', 'tools.standards', NEEDS_DOCUMENT, 'pdfa'),
  cmd(
    'accessibility-check',
    'command.accessibility-check.label',
    'tools.standards',
    NEEDS_DOCUMENT,
    'pdfa',
  ),
  cmd(
    'auto-tag-document-experimental',
    'command.auto-tag-document-experimental.label',
    'tools.standards',
    NEEDS_DOCUMENT,
    'pdfa',
  ),

  // App menu only
  cmd('close', 'command.close.label', 'app.file'),
  // Palette and keys only, not in the menu (W4.3b D7). They wrap, and need a document as the other
  // document commands do (D6).
  cmd('next-document', 'command.next-document.label', 'app.file'),
  cmd('previous-document', 'command.previous-document.label', 'app.file'),
  cmd('open-recent', 'command.open-recent.label', 'app.file', HAS_RECENT),
  cmd('save-as', 'command.save-as.label', 'app.file'),
  cmd('preferences', 'command.preferences.label', 'app.settings', OPEN_ANYTIME),
  cmd('keyboard-shortcuts', 'command.keyboard-shortcuts.label', 'app.settings', OPEN_ANYTIME),
  cmd('help', 'command.help.label', 'app.help', OPEN_ANYTIME),
  cmd('whats-different', 'command.whats-different.label', 'app.help', OPEN_ANYTIME),
  cmd('install-app', 'command.install-app.label', 'app.help', OPEN_ANYTIME, 'pwa_install'),
  cmd('about-elanero', 'command.about-elanero.label', 'app.help', OPEN_ANYTIME),

  // Ribbon forms (W4.3a S2): not in the app menu; Ctrl+F1 is the shared key of collapse-ribbon.
  cmd('collapse-ribbon', 'command.collapse-ribbon.label', 'app.ribbon', OPEN_ANYTIME),
  {
    ...cmd('compact-ribbon', 'command.compact-ribbon.label', 'app.ribbon', OPEN_ANYTIME),
    checked: (state) => state.ribbonCompact,
  },
];

export const COMMANDS: readonly CommandDef[] = DECLARED_COMMANDS.map((def) => {
  const icon = ICON_OVERRIDES[def.id];
  return icon === undefined ? def : { ...def, icon };
});

// The app menu's sections, in W1.6 section 6 order (a separator between sections).
export const MENU: readonly (readonly string[])[] = [
  ['open', 'open-recent', 'save', 'save-as', 'print', 'document-properties', 'close'],
  ['preferences', 'keyboard-shortcuts'],
  ['help', 'whats-different', 'install-app', 'about-elanero'],
];

// The tab row's quick-access buttons, in the desktop's order (W1.6 section 2). Below 1280 px only
// the last three stay (the table in W1.6 section 8 keeps Undo, Redo and Save).
export const QUICK_ACCESS: readonly string[] = ['select-tool', 'hand-tool', 'undo', 'redo', 'save'];
export const QUICK_ACCESS_NARROW: readonly string[] = ['undo', 'redo', 'save'];

export const REGISTRY: Registry = createRegistry(COMMANDS, GROUPS, MENU);
