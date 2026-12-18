import { useCallback, useEffect, useState } from "react";

import { THEME_STORAGE_KEY } from "@/lib/constants";
import { readStorage, writeStorage } from "@/lib/storage";

export type Theme = "dark" | "light";

function initialTheme(): Theme {
  if (typeof document !== "undefined" && document.documentElement.dataset.theme === "light") {
    return "light";
  }
  const stored = typeof window !== "undefined" ? readStorage(THEME_STORAGE_KEY) : null;
  return stored === "light" ? "light" : "dark";
}

export function useTheme() {
  const [theme, setTheme] = useState<Theme>(initialTheme);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    writeStorage(THEME_STORAGE_KEY, theme);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#111213" : "#fafaf9");
  }, [theme]);

  const toggleTheme = useCallback(() => {
    setTheme((current) => (current === "dark" ? "light" : "dark"));
  }, []);

  return { theme, toggleTheme };
}
