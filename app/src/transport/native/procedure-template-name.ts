import { z } from "zod";

// Mirrors the native Data name plus Clinic wire-safety rules. Do not normalize:
// this name is the exact authorized template identity, not a catalogue alias.
export const procedureTemplateName = z
  .string()
  .refine(
    (value) =>
      value.length > 0 &&
      value === value.trim() &&
      Array.from(value).length <= 140 &&
      !/[\p{C}<>]/u.test(value),
  );
