import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { server } from "./msw/server";
import { TEST_APP_ORIGIN } from "./network";

it("serves the next same-origin request after aborting a pending mock", async () => {
  const pendingPath = "/api/test/network-abort/pending";
  const livePath = "/api/test/network-abort/live";
  const controller = new AbortController();
  let markStarted!: () => void;
  let release!: () => void;
  const started = new Promise<void>((resolve) => {
    markStarted = resolve;
  });
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });

  server.use(
    http.get(pendingPath, async () => {
      markStarted();
      await pending;
      return HttpResponse.json({ result: "stale" });
    }),
    http.get(livePath, () => HttpResponse.json({ result: "live" })),
  );

  const requests: string[] = [];
  const unhandled: string[] = [];
  const bypassed: string[] = [];
  const recordStart = ({ request }: { request: Request }) => {
    requests.push(request.url);
  };
  const recordUnhandled = ({ request }: { request: Request }) => {
    unhandled.push(request.url);
  };
  const recordBypass = ({ request }: { request: Request }) => {
    bypassed.push(request.url);
  };

  server.events.on("request:start", recordStart);
  server.events.on("request:unhandled", recordUnhandled);
  server.events.on("response:bypass", recordBypass);
  try {
    const aborted = fetch(pendingPath, { signal: controller.signal });
    await Promise.race([
      started,
      aborted.then(() => {
        throw new Error("Pending fetch responded before its handler started");
      }),
    ]);

    controller.abort();
    const live = fetch(livePath);
    release();

    const [response] = await Promise.all([
      live,
      expect(aborted).rejects.toMatchObject({ name: "AbortError" }),
    ]);
    expect(response.status).toBe(200);
    expect(await response.json()).toStrictEqual({ result: "live" });
    expect(requests).toEqual([
      `${TEST_APP_ORIGIN}${pendingPath}`,
      `${TEST_APP_ORIGIN}${livePath}`,
    ]);
    expect(unhandled).toEqual([]);
    expect(bypassed).toEqual([]);
  } finally {
    release();
    server.events.removeListener("request:start", recordStart);
    server.events.removeListener("request:unhandled", recordUnhandled);
    server.events.removeListener("response:bypass", recordBypass);
  }
});
