import { ChevronDownIcon, CircleCheckIcon, CircleDotIcon, CircleIcon, ListTodoIcon } from "lucide-react";
import { useState } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";

export type Todo = { content: string; status: "pending" | "in_progress" | "completed" };

/** Daftar to-do agent di atas kotak ketik. Terbuka saat berjalan, terlipat saat semua selesai. */
export function Todos({ todos }: { todos: Todo[] }) {
  // undefined = user belum membuka/menutup, jadi ikut status.
  const [userOpen, setUserOpen] = useState<boolean>();
  const completed = todos.filter((t) => t.status === "completed").length;
  const done = completed === todos.length;
  const current = todos.find((t) => t.status === "in_progress");

  return (
    <Collapsible
      open={userOpen ?? !done}
      onOpenChange={setUserOpen}
      className="rounded-xl border bg-card text-sm shadow-xs"
    >
      <CollapsibleTrigger className="group flex w-full items-center gap-2 px-3 py-2 text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50 rounded-xl">
        <ListTodoIcon className="size-4 shrink-0 text-muted-foreground" />
        <span className="font-medium">{done ? "To-do selesai" : "To-do"}</span>
        <span className="min-w-0 truncate text-muted-foreground">
          {!done && current ? `· ${current.content}` : ""}
        </span>
        <span className="ml-auto shrink-0 tabular-nums text-muted-foreground">
          {completed}/{todos.length}
        </span>
        <span className="h-1.5 w-12 shrink-0 overflow-hidden rounded-full bg-muted" aria-hidden>
          <span className="block h-full rounded-full bg-primary transition-all" style={{ width: `${(completed / todos.length) * 100}%` }} />
        </span>
        <ChevronDownIcon className="size-4 shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-180" />
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ul className="flex max-h-48 flex-col gap-1.5 overflow-y-auto border-t px-3 py-2.5">
          {todos.map((t, i) => (
            <li key={i} className="flex items-start gap-2">
              {t.status === "completed" ? (
                <CircleCheckIcon className="mt-0.5 size-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
              ) : t.status === "in_progress" ? (
                <CircleDotIcon className="mt-0.5 size-4 shrink-0 animate-pulse text-amber-600 dark:text-amber-400" />
              ) : (
                <CircleIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground/60" />
              )}
              <span className={cn(t.status === "completed" && "text-muted-foreground line-through", t.status === "in_progress" && "font-medium")}>
                {t.content}
              </span>
            </li>
          ))}
        </ul>
      </CollapsibleContent>
    </Collapsible>
  );
}
