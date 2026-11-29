// Panggilan REST biasa (login, daftar thread, file). Chat sendiri lewat `useStream`.
// Semua same-origin, jadi cookie sesi (HttpOnly) ikut terkirim otomatis.

export type Me = { id: string; email: string };
export type ThreadInfo = { id: string; title: string; created_at: string };
export type FileInfo = { path: string; size: number; modified_at: string | null };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) throw new ApiError(response.status, `${path} → ${response.status}`);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function getMe(): Promise<Me | null> {
  try {
    return await request<Me>("/auth/me");
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) return null;
    throw e;
  }
}

export function login(email: string, password: string): Promise<void> {
  return request("/auth/login", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
}

export function logout(): Promise<void> {
  return request("/auth/logout", { method: "POST" });
}

export function listThreads(): Promise<ThreadInfo[]> {
  return request("/threads");
}

export async function listFiles(threadId: string): Promise<FileInfo[]> {
  try {
    return await request<FileInfo[]>(`/threads/${threadId}/files`);
  } catch (e) {
    // Thread yang belum punya pesan belum tercatat di server.
    if (e instanceof ApiError && e.status === 404) return [];
    throw e;
  }
}

export function fileUrl(threadId: string, path: string): string {
  return `/threads/${threadId}/files/content?path=${encodeURIComponent(path)}`;
}
