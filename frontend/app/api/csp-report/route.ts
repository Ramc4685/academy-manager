// Collector for Content-Security-Policy report-uri (QW5 report-only rollout).
// Browsers POST violation reports here; we log them server-side so the
// staging/prod bake is observable in request logs, then discard.
const MAX_REPORT_BYTES = 16 * 1024;

export async function POST(request: Request): Promise<Response> {
  // Anonymous and unauthenticated by design, so never buffer a large body.
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (!Number.isFinite(declared) || declared > MAX_REPORT_BYTES) {
    return new Response(null, { status: 413 });
  }
  try {
    const report = await request.text();
    if (report) {
      console.warn("[csp-report]", report.slice(0, 4000));
    }
  } catch {
    // A malformed or aborted report body is not worth a 5xx to the browser.
  }
  return new Response(null, { status: 204 });
}
