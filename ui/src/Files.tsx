import { DownloadIcon, FileTextIcon, FolderOpenIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { fileUrl, type FileInfo } from "./api";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** "/workspace/data/hasil.csv" → { name: "hasil.csv", folder: "/workspace/data" } */
function splitPath(path: string): { name: string; folder: string } {
  const i = path.lastIndexOf("/");
  return { name: path.slice(i + 1), folder: path.slice(0, i) || "/" };
}

/** Tombol "File" di kepala chat → panel samping berisi file hasil agent di thread ini. */
export function Files({ threadId, files }: { threadId: string; files: FileInfo[] }) {
  return (
    <Sheet>
      <SheetTrigger asChild>
        <Button variant="ghost" size="sm">
          <FolderOpenIcon />
          File
          <Badge variant="secondary" className="tabular-nums">
            {files.length}
          </Badge>
        </Button>
      </SheetTrigger>
      <SheetContent className="w-full sm:max-w-md">
        <SheetHeader>
          <SheetTitle>File di chat ini</SheetTitle>
          <SheetDescription>File yang dibuat agent. Klik untuk download.</SheetDescription>
        </SheetHeader>
        <ItemGroup className="gap-1 overflow-y-auto px-4 pb-4">
          {files.map((f) => {
            const { name, folder } = splitPath(f.path);
            return (
              <Item key={f.path} variant="outline" size="sm" asChild>
                <a href={fileUrl(threadId, f.path)} download title={f.path}>
                  <ItemMedia variant="icon">
                    <FileTextIcon />
                  </ItemMedia>
                  <ItemContent className="min-w-0">
                    <ItemTitle className="w-full truncate">{name}</ItemTitle>
                    <ItemDescription className="truncate">
                      {folder} · {formatSize(f.size)}
                    </ItemDescription>
                  </ItemContent>
                  <ItemActions>
                    <DownloadIcon className="size-4 text-muted-foreground" />
                  </ItemActions>
                </a>
              </Item>
            );
          })}
        </ItemGroup>
      </SheetContent>
    </Sheet>
  );
}
