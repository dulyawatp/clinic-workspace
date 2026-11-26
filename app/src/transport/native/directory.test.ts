import { afterEach, describe, expect, it, vi } from "vitest";
import { searchNativeDirectory } from "./directory";
import { setClinicRequestContext } from "./frappe";
import { clearNativeCsrfToken, fetchNativeSession } from "./session";

const signal = new AbortController().signal;
const session = {
  mode: "live",
  sessionEpoch: "epoch-one",
  user: { id: "user", displayName: "User", roles: ["DOC"] },
  capabilities: {},
  csrfToken: "memory-token",
};

async function authenticate() {
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
    Response.json({ message: session }),
  );
  await fetchNativeSession();
  setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch-one" });
}

afterEach(() => {
  clearNativeCsrfToken();
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

describe("native patient search", () => {
  it("posts body-only search with CSRF and workspace context and sanitizes rows", async () => {
    await authenticate();
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockResolvedValueOnce(
      Response.json({
        message: {
          items: [
            {
              workspace_patient_id: "cpr1_abc123",
              display_name: "Jane",
              private: "secret",
            },
          ],
          has_more: true,
          secret: "private",
        },
      }),
    );
    await expect(searchNativeDirectory("Jane", 2, signal)).resolves.toEqual({
      items: [{ workspace_patient_id: "cpr1_abc123", display_name: "Jane" }],
      has_more: true,
    });
    const url = fetchMock.mock.calls[1]?.[0];
    const init = fetchMock.mock.calls[1]?.[1];
    expect(url).toBe("/api/method/clinic_ui.api.directory.search_patients");
    expect(init).toMatchObject({
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });
    expect(init?.headers).toMatchObject({
      "content-type": "application/json",
      "X-Frappe-CSRF-Token": "memory-token",
      "X-Clinic-Workspace": "DOC",
      "X-Clinic-Session-Epoch": "epoch-one",
    });
    expect(JSON.parse(String(init?.body))).toEqual({ query: "Jane", page: 2 });
    expect(JSON.stringify(localStorage)).not.toContain("memory-token");
    expect(JSON.stringify(sessionStorage)).not.toContain("memory-token");
  });

  it("does not dispatch without a session token", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(
      searchNativeDirectory("private query", 0, signal),
    ).rejects.toEqual({ code: "AUTH_EXPIRED", retryable: false });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    null,
    { items: [], has_more: "yes" },
    {
      items: [{ workspace_patient_id: "native-id", display_name: "Jane" }],
      has_more: false,
    },
    {
      items: [
        {
          workspace_patient_id: `cpr1_${"a".repeat(804)}`,
          display_name: "Jane",
        },
      ],
      has_more: false,
    },
    {
      items: [{ workspace_patient_id: "cpr1_abc", display_name: "" }],
      has_more: false,
    },
    { items: "bad", has_more: false },
  ])(
    "rejects malformed response %# without leaking search",
    async (message) => {
      await authenticate();
      vi.mocked(fetch).mockResolvedValueOnce(Response.json({ message }));
      await expect(
        searchNativeDirectory("private query", 0, signal),
      ).rejects.toEqual({ code: "UPSTREAM_UNAVAILABLE", retryable: true });
    },
  );

  it("distinguishes permission denial from session expiry", async () => {
    await authenticate();
    vi.mocked(fetch)
      .mockResolvedValueOnce(
        Response.json({ secret: "private query" }, { status: 403 }),
      )
      .mockResolvedValueOnce(Response.json({ message: session }));
    await expect(
      searchNativeDirectory("private query", 0, signal),
    ).rejects.toEqual({ code: "FORBIDDEN", retryable: false });
  });

  it("maps upstream failure without exposing response or input", async () => {
    await authenticate();
    vi.mocked(fetch).mockResolvedValueOnce(
      Response.json({ error: "private query" }, { status: 500 }),
    );
    await expect(
      searchNativeDirectory("private query", 0, signal),
    ).rejects.toEqual({ code: "UPSTREAM_UNAVAILABLE", retryable: true });
  });

  it("rejects response after workspace context changes", async () => {
    await authenticate();
    vi.mocked(fetch).mockImplementationOnce(async () => {
      setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch-two" });
      return Response.json({ message: { items: [], has_more: false } });
    });
    await expect(
      searchNativeDirectory("private query", 0, signal),
    ).rejects.toEqual({ code: "UPSTREAM_UNAVAILABLE", retryable: true });
  });
});
