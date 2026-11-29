import { useCallback, useEffect, useRef, useState } from "react";
import { getMe, listThreads, logout, type Me, type ThreadInfo } from "./api";
import { Chat } from "./Chat";
import { Login } from "./Login";

/** Alamat `#/t/<thread_id>`. Pakai hash supaya tidak bentrok dengan path API `/threads/...`. */
function threadFromHash(): string | null {
  const match = /^#\/t\/([0-9a-f-]{36})$/i.exec(window.location.hash);
  return match ? match[1] : null;
}

type Opened = { key: number; threadId: string | null };

export function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [threads, setThreads] = useState<ThreadInfo[]>([]);
  // `key` berganti hanya saat user membuka thread lain / chat baru. Thread baru yang
  // dibuat SDK saat pesan pertama tidak mengganti komponen Chat yang sedang jalan.
  const [opened, setOpened] = useState<Opened>({ key: 0, threadId: threadFromHash() });
  const [current, setCurrent] = useState<string | null>(opened.threadId);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const refreshMe = useCallback(() => {
    getMe()
      .then(setMe)
      .catch(() => setMe(null));
  }, []);
  useEffect(refreshMe, [refreshMe]);

  const refreshThreads = useCallback(() => {
    listThreads()
      .then(setThreads)
      .catch(() => {});
  }, []);
  useEffect(() => {
    if (me) refreshThreads();
  }, [me, refreshThreads]);

  const open = useCallback((threadId: string | null) => {
    setOpened((o) => ({ key: o.key + 1, threadId }));
    setCurrent(threadId);
    setSidebarOpen(false);
    window.history.pushState(null, "", threadId ? `#/t/${threadId}` : "#/");
  }, []);

  // Tombol back/forward browser membuka thread di alamat itu.
  const currentRef = useRef(current);
  currentRef.current = current;
  useEffect(() => {
    const onHash = () => {
      const id = threadFromHash();
      if (id === currentRef.current) return;
      setCurrent(id);
      setOpened((o) => ({ key: o.key + 1, threadId: id }));
    };
    window.addEventListener("popstate", onHash);
    return () => window.removeEventListener("popstate", onHash);
  }, []);

  const onThreadId = useCallback(
    (id: string) => {
      setCurrent(id);
      window.history.replaceState(null, "", `#/t/${id}`);
      refreshThreads();
    },
    [refreshThreads],
  );

  if (me === undefined) return <div className="splash">Memuat…</div>;
  if (me === null) return <Login onDone={refreshMe} />;

  return (
    <div className={`layout${sidebarOpen ? " sidebar-open" : ""}`}>
      <aside className="sidebar">
        <button className="primary new-chat" onClick={() => open(null)}>
          + Chat baru
        </button>
        <nav className="thread-list" aria-label="Daftar chat">
          {threads.length === 0 && <p className="muted small">Belum ada chat.</p>}
          {threads.map((t) => (
            <button
              key={t.id}
              className={`thread-item${t.id === current ? " active" : ""}`}
              onClick={() => open(t.id)}
              title={t.title}
            >
              {t.title || "(tanpa judul)"}
            </button>
          ))}
        </nav>
        <div className="account">
          <span className="small muted" title={me.email}>
            {me.email}
          </span>
          <button
            className="ghost small"
            onClick={() => {
              void logout().finally(() => setMe(null));
            }}
          >
            Keluar
          </button>
        </div>
      </aside>
      <div className="backdrop" onClick={() => setSidebarOpen(false)} />
      <Chat
        key={opened.key}
        threadId={opened.threadId}
        onThreadId={onThreadId}
        onRunEnd={refreshThreads}
        onMenu={() => setSidebarOpen(true)}
      />
    </div>
  );
}
