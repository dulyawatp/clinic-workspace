# Clinic Admin: preview the layout being edited

- **Job (Operate).** In ADM-03, check the actual printed result before saving, applying or enabling a Clinical Note layout. The document, not the toolbar, is the focus. Preserve the existing Clinic components, language and workspace.
- **Approaches.** The canvas remains useful for arranging fields but cannot prove pagination or fonts. A saved-only preview misses unsaved changes. Use the current validated layout with native server-side Chromium and an unsaved fictional note. Never invoke automatic record selection, issue a certificate or store a preview File.
- **Interaction.** Place “ดูตัวอย่าง PDF” / “Preview PDF” beside the editor actions. A deliberate click replaces the editing area with the resulting PDF, a visible sample notice, “กลับไปแก้ไข” / “Back to editing”, “ดาวน์โหลด” / “Download” and “เปิดเพื่อพิมพ์” / “Open to print”. Print opens the same PDF in a viewer; it does not promise a system print dialog. Do not refetch for print or download.
- **States.** Preserve edits, title, revision and shared draft state on return, failure or cancellation. Never show an earlier PDF for changed input. Distinguish loading, expired access, stale revision and renderer failure. Do not discard edits or retry silently. A pending shared-draft choice must be resolved first.
- **Access and layout.** Use existing Thai/English controls, focus return, keyboard navigation and a titled viewer. Fit the page on desktop; wrap actions without horizontal screen scroll on mobile. Keep open/download available when inline viewing is unsupported. Test at 390×844 and 1440×1000.

## Native boundary

Only accept the existing safe layout vocabulary and optional paired format name/revision. Check ADM access and native Print Format permissions; no extra grants. No arbitrary HTML, external resources, patient identifiers, persisted sample lookup or dynamic letterhead. The PDF itself must visibly identify the sample, including static-only layouts. Keep the draft and published layout unchanged.

An applied disabled format was proven on UAT. A brand-new, unnamed format was **not**: native Browser looks up format metadata by name. Prove this case without a temporary database record before promising support. If unsupported, report the limitation rather than saving on behalf of the user.
