import { rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";

export default function globalTeardown(): void {
  const dataDir = process.env.E2E_DATA_DIR ?? join(tmpdir(), "bookfriend-e2e-data");
  if (basename(dataDir).startsWith("bookfriend-e2e-")) {
    rmSync(dataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
}
