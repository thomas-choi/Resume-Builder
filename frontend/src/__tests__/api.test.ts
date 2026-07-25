/** What the fetch wrappers actually put on the wire. */

import { afterEach, describe, expect, it, vi } from "vitest";

import { getProfile, ingest, loadGithub, saveGithubSource } from "../lib/api";

function mockFetch() {
  const fetchMock = vi.fn(
    async (_path: string, _init: RequestInit) => new Response("{}", { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function sentForm(fetchMock: ReturnType<typeof mockFetch>): FormData {
  return fetchMock.mock.calls[0][1].body as FormData;
}

const baseInput = {
  files: [],
  linkedinExports: [],
  githubUsername: "octocat",
  githubToken: "",
  useStagedGithub: false,
  freeText: "",
  profileId: "",
  jobId: "job-1",
};

describe("ingest", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("omits the GitHub token when it is blank", async () => {
    const fetchMock = mockFetch();
    await ingest({ ...baseInput, githubToken: "   " });
    expect(sentForm(fetchMock).has("github_token")).toBe(false);
  });

  it("sends the GitHub token when one is given", async () => {
    const fetchMock = mockFetch();
    await ingest({ ...baseInput, githubToken: " ghp-secret " });
    expect(sentForm(fetchMock).get("github_token")).toBe("ghp-secret");
  });

  it("sends every staged file under the same field name", async () => {
    const fetchMock = mockFetch();
    await ingest({
      ...baseInput,
      files: [new File(["a"], "CV.docx"), new File(["b"], "CV.pdf")],
    });
    const names = sentForm(fetchMock)
      .getAll("cv")
      .map((entry) => (entry as File).name);
    expect(names).toEqual(["CV.docx", "CV.pdf"]);
  });

  it("asks for the staged document instead of a fetch, with no credentials", async () => {
    const fetchMock = mockFetch();
    await ingest({
      ...baseInput,
      useStagedGithub: true,
      githubToken: "ghp-secret",
    });
    const form = sentForm(fetchMock);
    expect(form.get("use_staged_github")).toBe("true");
    // Nothing is fetched, so neither the username nor the token is sent.
    expect(form.has("github_username")).toBe(false);
    expect(form.has("github_token")).toBe(false);
  });
});

describe("GitHub staging", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("posts the username, the job id and a non-blank token", async () => {
    const fetchMock = mockFetch();
    await loadGithub({ username: "octocat", token: " ghp-secret ", jobId: "ui-1" });

    expect(fetchMock.mock.calls[0][0]).toBe("/github/load");
    const form = sentForm(fetchMock);
    expect(form.get("github_username")).toBe("octocat");
    expect(form.get("github_token")).toBe("ghp-secret");
    expect(form.get("job_id")).toBe("ui-1");
  });

  it("omits a blank token", async () => {
    const fetchMock = mockFetch();
    await loadGithub({ username: "octocat", token: "  ", jobId: "ui-1" });
    expect(sentForm(fetchMock).has("github_token")).toBe(false);
  });

  it("PUTs only the edited text", async () => {
    const fetchMock = mockFetch();
    await saveGithubSource("ui-1", "trimmed document");

    expect(fetchMock.mock.calls[0][0]).toBe("/github/ui-1");
    expect(fetchMock.mock.calls[0][1].method).toBe("PUT");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body as string)).toEqual({
      raw_text: "trimmed document",
    });
  });
});

describe("transport failures", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("names the unreachable API instead of reporting 'Failed to fetch'", async () => {
    // `fetch` rejects with a bare TypeError on a transport failure — a message
    // that reads as a bug in this code rather than a connection that dropped.
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    await expect(getProfile("alice")).rejects.toThrow(
      "Could not reach the API (/profile/alice) — is the server running?",
    );
  });

  it("still reports the server's reason for an HTTP error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "profile alice not found" }), {
            status: 404,
          }),
      ),
    );
    await expect(getProfile("alice")).rejects.toThrow("profile alice not found");
  });

  it("forwards React Query's abort signal so a cancelled request is discarded", async () => {
    const fetchMock = mockFetch();
    const controller = new AbortController();

    await getProfile("alice", controller.signal);

    expect(fetchMock.mock.calls[0][1].signal).toBe(controller.signal);
  });
});
