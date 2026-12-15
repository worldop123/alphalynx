"use client";

import { ArrowUpDown, Moon, Sun } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import type { ThemeMode } from "./tokens";
import { cn } from "./utils";

export type ColorHabit = "green-up" | "red-up";

interface LynxThemeContextValue {
  theme: ThemeMode;
  setTheme: (next: ThemeMode) => void;
  toggleTheme: () => void;
  colorHabit: ColorHabit;
  setColorHabit: (next: ColorHabit) => void;
  toggleColorHabit: () => void;
  upColor: string;
  downColor: string;
}

const LynxThemeContext = createContext<LynxThemeContextValue>({
  theme: "dark",
  setTheme: () => undefined,
  toggleTheme: () => undefined,
  colorHabit: "green-up",
  setColorHabit: () => undefined,
  toggleColorHabit: () => undefined,
  upColor: "#16C784",
  downColor: "#EA3943",
});

const STORAGE_KEY = "alphalynx:theme";
const COLOR_HABIT_KEY = "alphalynx:color-habit";

/**
 * 深色/浅色主题 & 涨跌颜色习惯上下文提供者（默认深色 + 绿涨红跌，支持切换红涨绿跌并持久化）。
 */
export function LynxThemeProvider({
  children,
  defaultTheme = "dark",
  defaultColorHabit = "green-up",
}: {
  children: ReactNode;
  defaultTheme?: ThemeMode;
  defaultColorHabit?: ColorHabit;
}): ReactElement {
  const [theme, setThemeState] = useState<ThemeMode>(defaultTheme);
  const [colorHabit, setColorHabitState] = useState<ColorHabit>(defaultColorHabit);

  const applyDom = useCallback((nextTheme: ThemeMode, nextHabit: ColorHabit) => {
    if (typeof document === "undefined") {
      return;
    }
    const root = document.documentElement;
    root.classList.remove("dark", "light", "color-red-up", "color-green-up");
    root.classList.add(nextTheme);
    root.classList.add(nextHabit === "red-up" ? "color-red-up" : "color-green-up");
  }, []);

  useEffect(() => {
    let resolvedTheme: ThemeMode = defaultTheme;
    let resolvedHabit: ColorHabit = defaultColorHabit;
    try {
      const savedTheme = window.localStorage.getItem(STORAGE_KEY);
      if (savedTheme === "light" || savedTheme === "dark") {
        resolvedTheme = savedTheme;
      }
      const savedHabit = window.localStorage.getItem(COLOR_HABIT_KEY);
      if (savedHabit === "red-up" || savedHabit === "green-up") {
        resolvedHabit = savedHabit;
      }
    } catch {
      // 隐私浏览模式下忽略 localStorage 不可用异常
    }
    setThemeState(resolvedTheme);
    setColorHabitState(resolvedHabit);
    applyDom(resolvedTheme, resolvedHabit);
  }, [applyDom, defaultColorHabit, defaultTheme]);

  const setTheme = useCallback(
    (next: ThemeMode) => {
      setThemeState(next);
      applyDom(next, colorHabit);
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch {
        // ignore
      }
    },
    [applyDom, colorHabit]
  );

  const toggleTheme = useCallback(() => {
    setTheme(theme === "dark" ? "light" : "dark");
  }, [setTheme, theme]);

  const setColorHabit = useCallback(
    (next: ColorHabit) => {
      setColorHabitState(next);
      applyDom(theme, next);
      try {
        window.localStorage.setItem(COLOR_HABIT_KEY, next);
      } catch {
        // ignore
      }
    },
    [applyDom, theme]
  );

  const toggleColorHabit = useCallback(() => {
    setColorHabit(colorHabit === "green-up" ? "red-up" : "green-up");
  }, [colorHabit, setColorHabit]);

  const upColor = colorHabit === "red-up" ? "#EA3943" : "#16C784";
  const downColor = colorHabit === "red-up" ? "#16C784" : "#EA3943";

  return (
    <LynxThemeContext.Provider
      value={{ theme, setTheme, toggleTheme, colorHabit, setColorHabit, toggleColorHabit, upColor, downColor }}
    >
      {children}
    </LynxThemeContext.Provider>
  );
}

export function useLynxTheme(): LynxThemeContextValue {
  return useContext(LynxThemeContext);
}

export function useColorHabit(): Pick<LynxThemeContextValue, "colorHabit" | "setColorHabit" | "toggleColorHabit" | "upColor" | "downColor"> {
  const { colorHabit, setColorHabit, toggleColorHabit, upColor, downColor } = useContext(LynxThemeContext);
  return { colorHabit, setColorHabit, toggleColorHabit, upColor, downColor };
}

/**
 * 涨跌颜色习惯快捷切换按钮（绿涨红跌 / 红涨绿跌）。
 */
export function ColorHabitToggle({
  className,
  greenUpLabel = "绿涨红跌",
  redUpLabel = "红涨绿跌",
}: {
  className?: string;
  greenUpLabel?: string;
  redUpLabel?: string;
}): ReactElement {
  const { colorHabit, toggleColorHabit } = useColorHabit();
  const isRedUp = colorHabit === "red-up";
  return (
    <button
      type="button"
      onClick={toggleColorHabit}
      data-testid="lynx-color-habit-toggle"
      aria-label="Toggle price color scheme"
      title={isRedUp ? "当前：红涨绿跌（点击切换绿涨红跌）" : "当前：绿涨红跌（点击切换红涨绿跌）"}
      className={cn(
        "lynx-glass inline-flex min-h-[36px] items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors hover:border-[#00E5FF]/50",
        className
      )}
    >
      <span
        className={cn(
          "inline-block h-2 w-2 rounded-full",
          isRedUp ? "bg-[#EA3943]" : "bg-[#16C784]"
        )}
      />
      <ArrowUpDown className="h-3 w-3 opacity-70" />
      <span className="whitespace-nowrap">{isRedUp ? redUpLabel : greenUpLabel}</span>
    </button>
  );
}

/**
 * 深色/浅色主题切换按钮。
 */
export function ThemeToggle({
  className,
  darkLabel = "深色",
  lightLabel = "浅色",
}: {
  className?: string;
  darkLabel?: string;
  lightLabel?: string;
}): ReactElement {
  const { theme, toggleTheme } = useLynxTheme();
  return (
    <button
      type="button"
      onClick={toggleTheme}
      data-testid="lynx-theme-toggle"
      aria-label="Toggle theme"
      className={cn(
        "lynx-glass inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors hover:border-[#00E5FF]/50",
        className
      )}
    >
      {theme === "dark" ? (
        <>
          <Moon className="h-3.5 w-3.5 text-[#00E5FF]" />
          <span>{darkLabel}</span>
        </>
      ) : (
        <>
          <Sun className="h-3.5 w-3.5 text-amber-500" />
          <span>{lightLabel}</span>
        </>
      )}
    </button>
  );
}
