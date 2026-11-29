import { BotIcon, ChevronsUpDownIcon, LogOutIcon, SquarePenIcon } from "lucide-react";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar";
import type { Me, ThreadInfo } from "./api";

type Props = {
  me: Me;
  threads: ThreadInfo[];
  current: string | null;
  onOpen: (threadId: string | null) => void;
  onLogout: () => void;
};

const DAY = 24 * 60 * 60 * 1000;

/** Kelompok chat per tanggal dibuat: Hari ini, Kemarin, 7 hari terakhir, … */
export function groupThreads(threads: ThreadInfo[], now = new Date()): { label: string; threads: ThreadInfo[] }[] {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const buckets: [string, number][] = [
    ["Hari ini", today],
    ["Kemarin", today - DAY],
    ["7 hari terakhir", today - 7 * DAY],
    ["30 hari terakhir", today - 30 * DAY],
    ["Lebih lama", -Infinity],
  ];
  const groups = buckets.map(([label]) => ({ label, threads: [] as ThreadInfo[] }));
  for (const t of threads) {
    const time = new Date(t.created_at).getTime();
    const index = buckets.findIndex(([, start]) => (Number.isNaN(time) ? start === -Infinity : time >= start));
    groups[index].threads.push(t);
  }
  return groups.filter((g) => g.threads.length > 0);
}

export function AppSidebar({ me, threads, current, onOpen, onLogout }: Props) {
  const { isMobile, setOpenMobile } = useSidebar();
  const open = (id: string | null) => {
    onOpen(id);
    if (isMobile) setOpenMobile(false);
  };
  const initial = me.email.slice(0, 1).toUpperCase();

  return (
    <Sidebar>
      <SidebarHeader>
        <div className="flex items-center gap-2 px-2 py-1.5 font-semibold">
          <span className="flex size-7 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <BotIcon className="size-4" />
          </span>
          my-agent
        </div>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton onClick={() => open(null)}>
              <SquarePenIcon />
              <span>Chat baru</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        {threads.length === 0 && <p className="px-4 py-2 text-sm text-muted-foreground">Belum ada chat.</p>}
        {groupThreads(threads).map((group) => (
          <SidebarGroup key={group.label}>
            <SidebarGroupLabel>{group.label}</SidebarGroupLabel>
            <SidebarMenu>
              {group.threads.map((t) => (
                <SidebarMenuItem key={t.id}>
                  <SidebarMenuButton isActive={t.id === current} onClick={() => open(t.id)} title={t.title}>
                    <span>{t.title || "(tanpa judul)"}</span>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </SidebarGroup>
        ))}
      </SidebarContent>

      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <SidebarMenuButton size="lg" className="data-[state=open]:bg-sidebar-accent">
                  <Avatar className="size-8 rounded-lg">
                    <AvatarFallback className="rounded-lg">{initial}</AvatarFallback>
                  </Avatar>
                  <span className="truncate text-sm">{me.email}</span>
                  <ChevronsUpDownIcon className="ml-auto" />
                </SidebarMenuButton>
              </DropdownMenuTrigger>
              <DropdownMenuContent side={isMobile ? "top" : "right"} align="end" className="min-w-56">
                <DropdownMenuLabel className="truncate font-normal text-muted-foreground">{me.email}</DropdownMenuLabel>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={onLogout}>
                  <LogOutIcon />
                  Keluar
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  );
}
