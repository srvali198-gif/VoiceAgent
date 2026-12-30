"use client";

import React, { createContext, useContext, useState, useEffect } from "react";
import { coolorsPalettes, ColorPalette, defaultPalette } from "@/data/colorPalettes";

export type ThemeMode = "light" | "dark";

interface PaletteContextType {
  /** Callwise redesign light/dark mode (drives the --cw-* tokens via data-cw-theme on <html>). */
  mode: ThemeMode;
  setMode: (mode: ThemeMode) => void;
  toggleMode: () => void;
  palette: ColorPalette;
  allPalettes: ColorPalette[];
  setPaletteById: (id: string) => void;
  isSwitcherOpen: boolean;
  setIsSwitcherOpen: (open: boolean) => void;
}

const THEME_KEY = "callwise_theme_mode";

const PaletteContext = createContext<PaletteContextType>({
  mode: "light",
  setMode: () => {},
  toggleMode: () => {},
  palette: defaultPalette,
  allPalettes: coolorsPalettes,
  setPaletteById: () => {},
  isSwitcherOpen: false,
  setIsSwitcherOpen: () => {},
});

function applyPaletteCss(found: ColorPalette) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.style.setProperty("--palette-page-bg", found.colors.pageBg);
  root.style.setProperty("--palette-card-bg", found.colors.cardBg);
  root.style.setProperty("--palette-card-border", found.colors.cardBorder);
  root.style.setProperty("--palette-surface-alt", found.colors.surfaceAlt);
  root.style.setProperty("--palette-text-primary", found.colors.textPrimary);
  root.style.setProperty("--palette-text-secondary", found.colors.textSecondary);
  root.style.setProperty("--palette-text-muted", found.colors.textMuted);
  root.style.setProperty("--palette-accent", found.colors.accent);
  root.style.setProperty("--palette-accent-hover", found.colors.accentHover);
  root.style.setProperty("--palette-accent-light", found.colors.accentLight);

  // Card 1
  root.style.setProperty("--palette-card1-bg", found.colors.metricCard1.bg);
  root.style.setProperty("--palette-card1-text", found.colors.metricCard1.text);
  root.style.setProperty("--palette-card1-badge-bg", found.colors.metricCard1.badgeBg);
  root.style.setProperty("--palette-card1-badge-text", found.colors.metricCard1.badgeText);
  root.style.setProperty("--palette-card1-icon-color", found.colors.metricCard1.iconColor);

  // Card 2
  root.style.setProperty("--palette-card2-bg", found.colors.metricCard2.bg);
  root.style.setProperty("--palette-card2-text", found.colors.metricCard2.text);
  root.style.setProperty("--palette-card2-badge-bg", found.colors.metricCard2.badgeBg);
  root.style.setProperty("--palette-card2-badge-text", found.colors.metricCard2.badgeText);
  root.style.setProperty("--palette-card2-icon-color", found.colors.metricCard2.iconColor);

  // Card 3
  root.style.setProperty("--palette-card3-bg", found.colors.metricCard3.bg);
  root.style.setProperty("--palette-card3-text", found.colors.metricCard3.text);
  root.style.setProperty("--palette-card3-badge-bg", found.colors.metricCard3.badgeBg);
  root.style.setProperty("--palette-card3-badge-text", found.colors.metricCard3.badgeText);
  root.style.setProperty("--palette-card3-icon-color", found.colors.metricCard3.iconColor);

  // Card 4
  root.style.setProperty("--palette-card4-bg", found.colors.metricCard4.bg);
  root.style.setProperty("--palette-card4-text", found.colors.metricCard4.text);
  root.style.setProperty("--palette-card4-badge-bg", found.colors.metricCard4.badgeBg);
  root.style.setProperty("--palette-card4-badge-text", found.colors.metricCard4.badgeText);
  root.style.setProperty("--palette-card4-icon-color", found.colors.metricCard4.iconColor);

  // Semantics
  root.style.setProperty("--palette-success", found.colors.success);
  root.style.setProperty("--palette-success-bg", found.colors.successBg);
  root.style.setProperty("--palette-success-text", found.colors.successText);
  root.style.setProperty("--palette-warning", found.colors.warning);
  root.style.setProperty("--palette-warning-bg", found.colors.warningBg);
  root.style.setProperty("--palette-error", found.colors.error);
  root.style.setProperty("--palette-error-bg", found.colors.errorBg);
}

export function PaletteProvider({ children }: { children: React.ReactNode }) {
  const [selectedId, setSelectedId] = useState<string>("vibrant-fiesta");
  const [isSwitcherOpen, setIsSwitcherOpen] = useState(false);
  const [mode, setModeState] = useState<ThemeMode>("light");

  useEffect(() => {
    try {
      const stored = localStorage.getItem(THEME_KEY);
      const initial: ThemeMode =
        stored === "dark" || stored === "light"
          ? stored
          : window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
      setModeState(initial);
    } catch {
      // storage unavailable: keep light
    }
  }, []);

  useEffect(() => {
    if (typeof document === "undefined") return;
    document.documentElement.setAttribute("data-cw-theme", mode);
  }, [mode]);

  const setMode = (next: ThemeMode) => {
    setModeState(next);
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {
      // storage error
    }
  };
  const toggleMode = () => setMode(mode === "dark" ? "light" : "dark");

  const currentPalette = coolorsPalettes.find((p) => p.id === selectedId) || defaultPalette;

  useEffect(() => {
    applyPaletteCss(currentPalette);
  }, [currentPalette]);

  const setPaletteById = (id: string) => {
    const found = coolorsPalettes.find((p) => p.id === id);
    if (found) {
      setSelectedId(id);
      try {
        localStorage.setItem("swaram_coolors_palette", id);
      } catch {
        // storage error
      }
    }
  };

  return (
    <PaletteContext.Provider
      value={{
        mode,
        setMode,
        toggleMode,
        palette: currentPalette,
        allPalettes: coolorsPalettes,
        setPaletteById,
        isSwitcherOpen,
        setIsSwitcherOpen,
      }}
    >
      {children}
    </PaletteContext.Provider>
  );
}

export function usePalette() {
  return useContext(PaletteContext);
}
