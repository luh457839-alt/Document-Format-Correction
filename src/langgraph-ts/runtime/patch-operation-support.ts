export const PHASE4_MATERIALIZED_PATCH_TYPES = new Set([
  "set_text",
  "set_font",
  "set_size",
  "set_line_spacing",
  "set_alignment",
  "set_font_color",
  "set_bold",
  "set_italic",
  "set_underline",
  "set_strike",
  "set_highlight_color",
  "set_all_caps",
  "set_page_layout",
  "set_paragraph_spacing",
  "set_paragraph_indent",
  "set_style_definition",
  "set_numbering_level",
  "set_settings_flag",
  "set_attribute",
  "set_attr",
  "remove_attr",
  "ensure_node",
  "remove_node",
  "replace_node_xml"
] as const);

export const PHASE4_STRUCTURED_REJECTIONS = new Set([
  "merge_paragraph",
  "split_paragraph"
] as const);

export const PHASE4_SYNTHETIC_TARGET_PREFIXES = [
  "target:document:section:0",
  "target:styles:",
  "target:numbering:",
  "target:settings:"
] as const;
