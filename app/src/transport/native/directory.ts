import type { AppError } from "../../domain/errors";
import { mapHttpError } from "../error-map";
import {
  captureClinicRequestContext,
  FRAPPE_CSRF_HEADER,
  frappeRequest,
} from "./frappe";
import { classifyNativeForbidden, nativeCsrfToken } from "./session";

const DIRECTORY_METHOD = "clinic_ui.api.directory.synthetic_patients";

function unavailable(): AppError {
  return { code: "UPSTREAM_UNAVAILABLE", retryable: true };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Reads the native synthetic-patient directory.
 *
 * Only the Frappe envelope is unwrapped; the returned `message` is validated by
 * the feature's native directory validator, which permits only the public row
 * fields. 401 is an expired session with no retry and 404 is unsupported. A 403
 * is reconciled through the authenticated bootstrap so a guest/expired session
 * becomes `AUTH_EXPIRED` while a genuine denial stays `FORBIDDEN`.
 */
export async function fetchNativeDirectoryBody(
  signal: AbortSignal,
): Promise<unknown> {
  const response = await frappeRequest(DIRECTORY_METHOD, {
    method: "GET",
    signal,
  });
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 401)
    throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (response.status === 404)
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, body);
  if (!isRecord(body) || !isRecord(body.message)) throw unavailable();
  return body.message;
}

export interface NativeDirectorySearchResult {
  items: { workspace_patient_id: string; display_name: string }[];
  has_more: boolean;
}

export async function searchNativeDirectory(
  query: string,
  page: number,
  signal: AbortSignal,
): Promise<NativeDirectorySearchResult> {
  const token = nativeCsrfToken();
  if (!token)
    throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
  const isCurrent = captureClinicRequestContext();
  const response = await frappeRequest(
    "clinic_ui.api.directory.search_patients",
    {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify({ query, page }),
      signal,
    },
  );
  const body: unknown = await response.json().catch(() => null);
  if (!isCurrent()) throw unavailable();
  if (response.status === 401)
    throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
  if (response.status === 403) {
    const error = await classifyNativeForbidden(signal);
    if (!isCurrent()) throw unavailable();
    throw error;
  }
  if (response.status === 404)
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, body);
  if (!isRecord(body) || !isRecord(body.message)) throw unavailable();
  const { items, has_more } = body.message;
  if (
    !Array.isArray(items) ||
    items.length > 1000 ||
    typeof has_more !== "boolean"
  )
    throw unavailable();
  const seen = new Set<string>();
  return {
    items: items.map((item: unknown) => {
      if (
        !isRecord(item) ||
        typeof item.workspace_patient_id !== "string" ||
        item.workspace_patient_id.length > 808 ||
        !/^cpr1_[A-Za-z0-9_-]+$/.test(item.workspace_patient_id) ||
        seen.has(item.workspace_patient_id) ||
        typeof item.display_name !== "string" ||
        !item.display_name.trim() ||
        item.display_name.length > 256 ||
        [...item.display_name].some((char) => {
          const code = char.charCodeAt(0);
          return code < 32 || code === 127;
        })
      )
        throw unavailable();
      seen.add(item.workspace_patient_id);
      return {
        workspace_patient_id: item.workspace_patient_id,
        display_name: item.display_name,
      };
    }),
    has_more,
  };
}
