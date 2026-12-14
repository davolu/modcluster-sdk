/** Private Support workspaces on modcluster.com: add your own help docs, then chat with them. Hosted only. */
import { AuthenticationError, ModClusterAPIError, UnknownModelError } from "./errors.js";
import { USER_AGENT } from "./api.js";

export interface SupportWorkspace {
  id: string;
  name: string;
  public_key: string;
  allowed_origins: string[];
  docs: number;
  chars: number;
  created_at: string;
}

export interface SupportDoc {
  id: string;
  name: string;
  source: "paste" | "file" | "url";
  source_url: string | null;
  chars: number;
  sentences: number;
  preview: string;
  created_at: string;
}

export class SupportWorkspaces {
  private base: string;

  constructor(
    private apiKey: string | undefined,
    baseUrl: string,
    private fetchImpl: typeof fetch,
  ) {
    if (!apiKey) {
      throw new AuthenticationError(
        "Private Support workspaces need an API key. Set MODCLUSTER_API_KEY or pass apiKey. Get a key at https://modcluster.com/dashboard/keys.",
      );
    }
    this.base = baseUrl.replace(/\/+$/, "") + "/api/v1/support";
  }

  private async call(method: string, path: string, body?: unknown, form?: FormData): Promise<any> {
    const headers: Record<string, string> = { Authorization: "Bearer " + this.apiKey, "User-Agent": USER_AGENT };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const res = await this.fetchImpl(this.base + path, {
      method,
      headers,
      body: form ?? (body !== undefined ? JSON.stringify(body) : undefined),
    });
    const text = await res.text();
    let payload: any = {};
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = { error: text };
      }
    }
    const message = typeof payload?.error === "string" && payload.error ? payload.error : "HTTP " + res.status;
    if (res.status === 401 || res.status === 403) throw new AuthenticationError(message);
    if (res.status === 404) throw new UnknownModelError(message);
    if (!res.ok) throw new ModClusterAPIError(message, res.status);
    return payload;
  }

  async listWorkspaces(): Promise<SupportWorkspace[]> {
    return (await this.call("GET", "/workspaces")).workspaces;
  }

  async createWorkspace(name: string): Promise<SupportWorkspace> {
    return (await this.call("POST", "/workspaces", { name })).workspace;
  }

  async getWorkspace(id: string): Promise<{ workspace: SupportWorkspace; docs: SupportDoc[] }> {
    return this.call("GET", "/workspaces/" + encodeURIComponent(id));
  }

  async updateWorkspace(id: string, patch: { name?: string; allowedOrigins?: string[]; rotateKey?: boolean }): Promise<SupportWorkspace> {
    const body: Record<string, unknown> = {};
    if (patch.name !== undefined) body.name = patch.name;
    if (patch.allowedOrigins !== undefined) body.allowed_origins = patch.allowedOrigins;
    if (patch.rotateKey) body.rotate_key = true;
    return (await this.call("PATCH", "/workspaces/" + encodeURIComponent(id), body)).workspace;
  }

  async deleteWorkspace(id: string): Promise<void> {
    await this.call("DELETE", "/workspaces/" + encodeURIComponent(id));
  }

  async listDocs(id: string): Promise<SupportDoc[]> {
    return (await this.call("GET", "/workspaces/" + encodeURIComponent(id) + "/docs")).docs;
  }

  async addText(id: string, text: string, name = "Pasted text"): Promise<any> {
    return this.call("POST", "/workspaces/" + encodeURIComponent(id) + "/docs", { name, text });
  }

  async addUrl(id: string, url: string, maxPages = 3): Promise<any> {
    return this.call("POST", "/workspaces/" + encodeURIComponent(id) + "/docs", { url, max_pages: maxPages });
  }

  /** Upload file bytes (.md, .txt, .pdf, .docx, .html or .csv, up to 3 MB). */
  async uploadFile(id: string, filename: string, bytes: Uint8Array | Blob): Promise<any> {
    const form = new FormData();
    form.append("file", bytes instanceof Blob ? bytes : new Blob([bytes as BlobPart]), filename);
    return this.call("POST", "/workspaces/" + encodeURIComponent(id) + "/docs", undefined, form);
  }

  async deleteDoc(id: string, docId: string): Promise<void> {
    await this.call("DELETE", "/workspaces/" + encodeURIComponent(id) + "/docs/" + encodeURIComponent(docId));
  }

  /** One support turn answered from the workspace's docs. Use "default" for the sample store. */
  async chat(id: string, message: string, history: string[] = []): Promise<any> {
    return (await this.call("POST", "/chat", { workspace: id, message, history })).output;
  }
}
