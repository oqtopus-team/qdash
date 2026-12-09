import { readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";

import ts from "typescript";
import { describe, expect, it } from "vite-plus/test";

const UI_DIR = resolve(__dirname, "../..");
const SRC_DIR = resolve(UI_DIR, "src");
const GLOBALS_CSS = resolve(SRC_DIR, "styles/globals.css");
// Generated API code never renders markup.
const SKIPPED_DIRS = new Set(["client", "schemas", "node_modules", "__tests__"]);

const SEMANTIC = "primary|secondary|accent|info|success|warning|error";
const SOLID_ALERT = /^alert-(info|success|warning|error)$/;
const ALERT_TINT = /^alert-(soft|outline|dash)$/;
// An opacity suffix (`bg-info/10`) is a tint that keeps base-content readable.
const SOLID_BG = new RegExp(`^bg-(${SEMANTIC})$`);
// Only an opaque neutral fill hides the solid one behind it; `bg-base-100/0` does not.
const RESET_SURFACE = /^bg-base-(100|200|300)$/;
// Ghost and outline buttons draw base-content or a semantic foreground on whatever sits
// behind them, and a solid semantic button can match or clash with the fill around it.
const LOW_CONTRAST_BUTTON = new RegExp(`^btn-(ghost|outline|${SEMANTIC})$`);

type JsxNode = ts.JsxElement | ts.JsxSelfClosingElement;
/** One class list a `className` value can render, depending on which branches run. */
type ClassVariant = ReadonlySet<string>;

interface ContrastViolation {
  line: number;
  surface: string;
  button: string;
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return SKIPPED_DIRS.has(entry.name) ? [] : sourceFiles(path);
    return /\.tsx?$/.test(path) && !/\.(test|spec)\./.test(path) ? [path] : [];
  });
}

const tokensOf = (text: string) => text.split(/\s+/).filter(Boolean);

/** Combines independent class sources, such as `cn()` arguments or template spans. */
function product(parts: ClassVariant[][]): ClassVariant[] {
  let result: ClassVariant[] = [new Set()];
  for (const part of parts) {
    const next = new Map<string, ClassVariant>();
    for (const left of result) {
      for (const right of part) {
        const merged = new Set([...left, ...right]);
        next.set([...merged].sort().join(" "), merged);
      }
    }
    result = [...next.values()];
  }
  return result;
}

/**
 * Expands a `className` expression into every class list it can render. Ternary branches
 * and `cond && "x"` stay separate, so `cn("alert alert-info", soft && "alert-soft")` keeps
 * its solid variant. Values the scanner cannot read, such as props, add no classes.
 */
function classVariants(node: ts.Node): ClassVariant[] {
  if (ts.isStringLiteralLike(node)) return [new Set(tokensOf(node.text))];
  if (ts.isJsxExpression(node) || ts.isParenthesizedExpression(node)) {
    return node.expression ? classVariants(node.expression) : [new Set()];
  }
  if (ts.isTemplateExpression(node)) {
    return product([
      [new Set(tokensOf(node.head.text))],
      ...node.templateSpans.flatMap((span) => [
        classVariants(span.expression),
        [new Set(tokensOf(span.literal.text))],
      ]),
    ]);
  }
  if (ts.isConditionalExpression(node)) {
    return [...classVariants(node.whenTrue), ...classVariants(node.whenFalse)];
  }
  if (ts.isBinaryExpression(node)) {
    const operator = node.operatorToken.kind;
    if (operator === ts.SyntaxKind.AmpersandAmpersandToken) {
      return [new Set(), ...classVariants(node.right)];
    }
    if (
      operator === ts.SyntaxKind.BarBarToken ||
      operator === ts.SyntaxKind.QuestionQuestionToken
    ) {
      return [...classVariants(node.left), ...classVariants(node.right)];
    }
  }
  if (ts.isCallExpression(node)) return product(node.arguments.map(classVariants));
  if (ts.isArrayLiteralExpression(node)) return product(node.elements.map(classVariants));
  return [new Set()];
}

/**
 * Lists every low-contrast button (ghost, outline, or semantic) rendered inside a solid
 * semantic fill, such as a solid `alert-info` or an opaque `bg-primary`, with no opaque
 * neutral `bg-base-*` surface between them on every branch.
 *
 * The scanner follows JSX nesting within one file. It does not resolve custom components,
 * so a button rendered by `<DismissButton />` inside a solid alert goes unchecked; keep
 * actions inline or give the extracted component its own neutral surface.
 */
function findSolidSurfaceButtons(file: string, source: string): ContrastViolation[] {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const violations: ContrastViolation[] = [];
  const lineOf = (node: ts.Node) => sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;

  const variantsOf = (node: JsxNode) => {
    const opening = ts.isJsxElement(node) ? node.openingElement : node;
    const attribute = opening.attributes.properties.find(
      (prop): prop is ts.JsxAttribute =>
        ts.isJsxAttribute(prop) && prop.name.getText(sf) === "className",
    );
    return attribute?.initializer ? classVariants(attribute.initializer) : [new Set<string>()];
  };

  const solidSurface = (classes: ClassVariant): string | null => {
    const tokens = [...classes];
    const alert = tokens.find((token) => SOLID_ALERT.test(token));
    if (alert && !tokens.some((token) => ALERT_TINT.test(token))) return alert;
    return tokens.find((token) => SOLID_BG.test(token)) ?? null;
  };

  // `surface` is the nearest solid fill above the node, or null under a neutral surface.
  const visit = (node: ts.Node, surface: { name: string; line: number } | null) => {
    if (!ts.isJsxElement(node) && !ts.isJsxSelfClosingElement(node)) {
      ts.forEachChild(node, (child) => visit(child, surface));
      return;
    }
    const variants = variantsOf(node);
    if (surface) {
      const button = variants
        .filter((classes) => classes.has("btn"))
        .flatMap((classes) => [...classes])
        .find((token) => LOW_CONTRAST_BUTTON.test(token));
      if (button) violations.push({ line: lineOf(node), surface: surface.name, button });
    }
    // Any branch that renders a solid fill makes the children unsafe; only a neutral fill
    // present on every branch makes them safe again.
    let inner = surface;
    const solid = variants.map(solidSurface).find((name) => name !== null);
    if (solid) inner = { name: solid, line: lineOf(node) };
    else if (variants.every((classes) => [...classes].some((t) => RESET_SURFACE.test(t)))) {
      inner = null;
    }
    if (ts.isJsxElement(node)) {
      ts.forEachChild(node.openingElement, (child) => visit(child, surface));
      for (const child of node.children) visit(child, inner);
    } else {
      ts.forEachChild(node, (child) => visit(child, surface));
    }
  };

  visit(sf, null);
  return violations;
}

describe("solid surface button scanner", () => {
  const scan = (source: string) => findSolidSurfaceButtons("fixture.tsx", source);

  it("flags an outline error button inside a solid alert", () => {
    const source = `export const Bar = () => (
      <div className="alert alert-info">
        <button className="btn btn-sm btn-error btn-outline">Delete</button>
      </div>
    );`;
    expect(scan(source)).toEqual([{ line: 3, surface: "alert-info", button: "btn-error" }]);
  });

  it("flags a ghost button inside a conditional solid alert", () => {
    const source = `export const Notice = ({ ok }: { ok: boolean }) => (
      <div className={\`alert \${ok ? "alert-success" : "alert-error"}\`}>
        {ok && <button className="btn btn-ghost">Dismiss</button>}
      </div>
    );`;
    expect(scan(source)).toEqual([{ line: 3, surface: "alert-success", button: "btn-ghost" }]);
  });

  it("flags a button inside an opaque semantic background", () => {
    const source = `export const Banner = () => (
      <div className={cn("p-2", "bg-primary")}><span><a className="btn btn-outline">Open</a></span></div>
    );`;
    expect(scan(source)).toEqual([{ line: 2, surface: "bg-primary", button: "btn-outline" }]);
  });

  it("flags a solid alert whose softening class is conditional", () => {
    const source = `export const Notice = ({ soft }: { soft: boolean }) => (
      <div className={cn("alert alert-info", soft && "alert-soft")}>
        <button className="btn btn-ghost">Dismiss</button>
      </div>
    );`;
    expect(scan(source)).toEqual([{ line: 3, surface: "alert-info", button: "btn-ghost" }]);
  });

  it.each([
    ["a conditional neutral surface", 'className={cond ? "bg-base-100" : ""}'],
    ["a transparent neutral surface", 'className="bg-base-100/0"'],
  ])("flags a button behind %s inside a solid alert", (_label, attribute) => {
    const source = `export const Notice = ({ cond }: { cond: boolean }) => (
      <div className="alert alert-info">
        <div ${attribute}><button className="btn btn-ghost">Dismiss</button></div>
      </div>
    );`;
    expect(scan(source)).toEqual([{ line: 3, surface: "alert-info", button: "btn-ghost" }]);
  });

  it("accepts a conditional alert that is soft on every branch", () => {
    const source = `export const Notice = ({ cond }: { cond: boolean }) => (
      <div className={cond ? "alert alert-info alert-soft" : "alert alert-error alert-soft"}>
        <button className="btn btn-ghost">Dismiss</button>
      </div>
    );`;
    expect(scan(source)).toEqual([]);
  });

  it("does not follow buttons into custom components", () => {
    const source = `export const Notice = () => (
      <div className="alert alert-info"><DismissButton /></div>
    );`;
    // Documents the single-file limitation described on findSolidSurfaceButtons.
    expect(scan(source)).toEqual([]);
  });

  it.each([
    ["a neutral surface", "rounded-box bg-base-200"],
    ["a soft alert", "alert alert-info alert-soft"],
    ["an outline alert", "alert alert-error alert-outline"],
    ["a translucent tint", "bg-error/10 text-base-content"],
  ])("accepts buttons on %s", (_label, className) => {
    const source = `export const Bar = () => (
      <div className="${className}">
        <button className="btn btn-sm btn-error btn-outline">Delete</button>
        <button className="btn btn-sm btn-ghost">Clear</button>
      </div>
    );`;
    expect(scan(source)).toEqual([]);
  });

  it("accepts a solid alert with text only", () => {
    const source = `export const Notice = () => (
      <div role="alert" className="alert alert-warning"><span>Read only</span></div>
    );`;
    expect(scan(source)).toEqual([]);
  });

  it("accepts a button behind a neutral surface nested in a solid fill", () => {
    const source = `export const Panel = () => (
      <div className="bg-primary">
        <div className="bg-base-100"><button className="btn btn-ghost">Close</button></div>
      </div>
    );`;
    expect(scan(source)).toEqual([]);
  });
});

describe("solid surface buttons in the UI", () => {
  it("keeps ghost, outline, and semantic buttons off solid semantic fills", () => {
    const violations = sourceFiles(SRC_DIR).flatMap((file) =>
      findSolidSurfaceButtons(file, readFileSync(file, "utf8")).map(
        ({ line, surface, button }) =>
          `${relative(UI_DIR, file)}:${line} ${button} on solid ${surface}`,
      ),
    );
    // Add alert-soft or alert-outline to the alert, or move the actions to a bg-base-* surface.
    expect(violations).toEqual([]);
  });
});

type Rgb = [number, number, number];
type Theme = "light" | "dark";

function themeTokens(css: string, theme: Theme): Map<string, string> {
  const start = css.indexOf(`[data-theme="${theme}"] {`);
  if (start < 0) throw new Error(`globals.css has no ${theme} theme block`);
  const body = css.slice(start, css.indexOf("}", start));
  const tokens = new Map<string, string>();
  for (const match of body.matchAll(/--color-([\w-]+):\s*([^;!]+?)\s*(?:!important)?\s*;/g)) {
    tokens.set(match[1], match[2]);
  }
  return tokens;
}

/** Parses a hex or rgba() color, compositing any alpha over `backdrop`. */
function parseColor(value: string, backdrop?: Rgb): Rgb {
  const hex = value.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (hex) {
    const digits = hex[1].length === 3 ? [...hex[1]].map((d) => d + d).join("") : hex[1];
    return [0, 2, 4].map((i) => parseInt(digits.slice(i, i + 2), 16)) as Rgb;
  }
  const rgba = value.match(
    /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+))?\)$/,
  );
  if (!rgba) throw new Error(`Unsupported color: ${value}`);
  const channels = [rgba[1], rgba[2], rgba[3]].map(Number);
  const alpha = rgba[4] === undefined ? 1 : Number(rgba[4]);
  if (alpha < 1 && !backdrop) throw new Error(`Translucent color needs a backdrop: ${value}`);
  return channels.map((c, i) =>
    alpha < 1 && backdrop ? c * alpha + backdrop[i] * (1 - alpha) : c,
  ) as Rgb;
}

// WCAG 2.1 relative luminance: https://www.w3.org/TR/WCAG21/#dfn-relative-luminance
function luminance(rgb: Rgb): number {
  const [r, g, b] = rgb.map((channel) => {
    const c = channel / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(a: Rgb, b: Rgb): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

describe("contrast math", () => {
  it("matches the WCAG reference ratios", () => {
    expect(contrastRatio([0, 0, 0], [255, 255, 255])).toBeCloseTo(21, 5);
    expect(contrastRatio(parseColor("#777"), parseColor("#ffffff"))).toBeCloseTo(4.48, 2);
    expect(parseColor("rgba(255, 255, 255, 0.5)", [0, 0, 0])).toEqual([127.5, 127.5, 127.5]);
  });
});

describe.each<Theme>(["light", "dark"])("%s theme tokens", (theme) => {
  const AA_TEXT = 4.5;
  const tokens = themeTokens(readFileSync(GLOBALS_CSS, "utf8"), theme);
  const base100 = parseColor(tokens.get("base-100") ?? "");
  // Translucent tokens render over the page surface.
  const color = (name: string) => {
    const value = tokens.get(name);
    if (!value) throw new Error(`${theme} theme is missing --color-${name}`);
    return parseColor(value, base100);
  };
  const surfaces = ["base-100", "base-200"];
  const semantic = SEMANTIC.split("|");

  it.each(surfaces)("keeps base-content readable on %s", (surface) => {
    expect(contrastRatio(color("base-content"), color(surface))).toBeGreaterThanOrEqual(AA_TEXT);
  });

  it.each(semantic)("keeps %s-content readable on its fill", (name) => {
    expect(contrastRatio(color(`${name}-content`), color(name))).toBeGreaterThanOrEqual(AA_TEXT);
  });

  // Outline and link buttons, badges, and text-* classes draw the semantic color as text.
  it.each(semantic.flatMap((name) => surfaces.map((surface) => [name, surface])))(
    "keeps %s text readable on %s",
    (name, surface) => {
      expect(contrastRatio(color(name), color(surface))).toBeGreaterThanOrEqual(AA_TEXT);
    },
  );
});
