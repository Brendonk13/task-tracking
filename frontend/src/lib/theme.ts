import { useCallback, useState } from "react"

export type Theme = "light" | "dark"

/**
 * localStorage key for the chosen theme. The inline script in index.html reads the same
 * key before first paint, so keep the two in sync.
 */
export const THEME_STORAGE_KEY = "theme"

function storedTheme(): Theme | null {
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY)
    return value === "light" || value === "dark" ? value : null
  } catch {
    // Storage can be blocked (private mode, site data disabled); fall back to the OS setting.
    return null
  }
}

function systemTheme(): Theme {
  // matchMedia is missing in jsdom, hence the optional call.
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light"
}

/** The theme to start in: the saved choice if there is one, else the OS setting. */
export function initialTheme(): Theme {
  return storedTheme() ?? systemTheme()
}

/** Tailwind's `dark:` variant and the `.dark` palette in index.css both key off this class. */
export function applyTheme(theme: Theme): void {
  document.documentElement.classList.toggle("dark", theme === "dark")
}

export function useTheme(): { theme: Theme; toggleTheme: () => void } {
  const [theme, setTheme] = useState<Theme>(() => {
    const initial = initialTheme()
    applyTheme(initial)
    return initial
  })

  const toggleTheme = useCallback(() => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark"
      applyTheme(next)
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, next)
      } catch {
        // Not persisted; the choice still holds for this page load.
      }
      return next
    })
  }, [])

  return { theme, toggleTheme }
}
