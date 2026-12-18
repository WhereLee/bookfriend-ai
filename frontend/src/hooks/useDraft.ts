import { useCallback, useMemo, useState } from "react";

import { draftKey, readStorage, removeStorage, writeStorage } from "@/lib/storage";

export interface DraftController {
  value: string;
  setValue: (value: string) => void;
  clear: () => void;
}

export function useDraft(key: string): DraftController {
  const [stored, setStored] = useState(() => ({
    key,
    value: readStorage(draftKey(key)) ?? "",
  }));
  // Derive on key change instead of syncing in an effect; switching back to a
  // previous session reads whatever was last persisted for that key.
  const value = stored.key === key ? stored.value : (readStorage(draftKey(key)) ?? "");

  const setValue = useCallback(
    (next: string) => {
      setStored({ key, value: next });
      const storageKey = draftKey(key);
      if (next) writeStorage(storageKey, next);
      else removeStorage(storageKey);
    },
    [key],
  );

  const clear = useCallback(() => {
    setStored({ key, value: "" });
    removeStorage(draftKey(key));
  }, [key]);

  return useMemo(() => ({ value, setValue, clear }), [value, setValue, clear]);
}
