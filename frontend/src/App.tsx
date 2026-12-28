import { MemoryAdminApp } from "@/features/memoryAdmin/MemoryAdminApp";
import { NovelApp } from "@/features/novel/NovelApp";

export function isMemoryAdminLocation(search: string = window.location.search): boolean {
  try {
    return new URLSearchParams(search).get("memory") === "1";
  } catch {
    return false;
  }
}

export function App() {
  return isMemoryAdminLocation() ? <MemoryAdminApp /> : <NovelApp />;
}
