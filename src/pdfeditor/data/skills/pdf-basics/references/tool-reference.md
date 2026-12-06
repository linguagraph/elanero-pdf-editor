# Tool reference

One line per group. Every name is a tool in `tools/list`. Arguments are described in each tool's
own schema; this page says which group a tool belongs to.

- Documents: `open_document`, `list_documents`, `close_document`, `save`, `save_as`, `undo`, `redo`.
- Reading: `get_metadata`, `get_outline`, `get_page_info`, `get_text`, `render_page`, `search`,
  `list_page_objects`, `list_annotations`, `list_attachments`, `list_form_fields`,
  `list_redaction_marks`, `signature_status`.
- Redaction: `redaction_mark`, `redaction_apply`, `redaction_remove_marks`, `redaction_restyle_marks`.
- Pages: `pages_insert_blank`, `pages_insert_file`, `pages_insert_image`, `pages_delete`,
  `pages_duplicate`, `pages_move`, `pages_replace`, `pages_rotate`, `pages_crop_margins`,
  `pages_crop_rect`, `pages_trim_white_margins`, `pages_set_labels`.
- Whole files: `merge_files`, `split_document`, `extract_pages`.
- Comments: `annotations_create`, `annotations_highlight_text`, `annotations_mark_text`,
  `annotations_reply`, `annotations_set_text`, `annotations_restyle`, `annotations_delete`,
  `annotations_import_xfdf`.
- Content and marks: `content_add_text`, `content_add_image`, `content_add_shape`,
  `content_replace_text`, `content_replace_image`, `content_delete`, `marks_watermark`,
  `marks_header_footer`, `marks_background`, `marks_remove`.
- Bookmarks: `outline_add`, `outline_delete`, `outline_move`, `outline_rename`,
  `outline_set_destination`.
- Clean-up and files: `document_sanitize`, `document_set_metadata`, `attachments_add`,
  `attachments_remove`, `optimize_to_file`.
- Scanned pages and output: `ocr_document`, `export_document`, `export_page_images`.
