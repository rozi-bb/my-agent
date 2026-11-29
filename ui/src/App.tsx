import { useCallback, useEffect, useRef, useState } from "react";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { Spinner } from "@/components/ui/spinner";
import { getMe, listThreads, logout, type Me, type ThreadInfo } from "./api";
import { AppSidebar } from "./AppSidebar";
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

  if (me === undefined)
    return (
      <div className="flex min-h-svh items-center justify-center gap-2 text-sm text-muted-foreground">
        <Spinner /> Memuat…
      </div>
    );
  if (me === null) return <Login onDone={refreshMe} />;

  const title = threads.find((t) => t.id === current)?.title;
  return (
    <SidebarProvider>
      <AppSidebar
        me={me}
        threads={threads}
        current={current}
        onOpen={open}
        onLogout={() => {
          void logout().finally(() => setMe(null));
        }}
      />
      <SidebarInset className="h-svh min-w-0 overflow-hidden">
        <Chat
          key={opened.key}
          threadId={opened.threadId}
          title={current ? title || "Chat" : "Chat baru"}
          onThreadId={onThreadId}
          onRunEnd={refreshThreads}
        />
      </SidebarInset>
    </SidebarProvider>
  );
}
