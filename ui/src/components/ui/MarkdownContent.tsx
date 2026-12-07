"use client";

import React, { useEffect, useMemo, useRef } from "react";
import { parseMarkdown } from "@tanstack/markdown";
import {
  Markdown,
  type MarkdownComponentProps,
  type MarkdownComponents,
} from "@tanstack/markdown/react";
import { useQuery } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { ImageIcon, BarChart3, Code2 } from "lucide-react";
import { CodeBlock } from "@/components/features/chat/CodeBlock";
import { renderMermaid } from "@/lib/chatMermaid";
import { createHeadingSlugger, markdownOptions } from "@/lib/markdown";

const ChatPlotlyChart = dynamic(
  () => import("@/components/features/chat/ChatPlotlyChart").then((m) => m.ChatPlotlyChart),
  { ssr: false },
);

/**
 * Renders a mermaid diagram from a code string on the client. Rendering goes
 * through the shared strict renderer so this view and chat never leave a
 * looser Mermaid config behind for each other.
 */
function MermaidDiagram({ code }: { code: string }) {
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    void renderMermaid(code, "default", { links: "keep" }).then((result) => {
      const container = containerRef.current;
      if (cancelled || !container) return;
      if (result.status === "ok") {
        // Sanitized by renderMermaid: strict mode, no scripts or event handlers.
        container.innerHTML = result.svg;
      } else {
        // Fallback: show the source
        container.textContent = code;
      }
    });
    return () => {
      cancelled = true;
    };
  }, [code]);

  return <div ref={containerRef} className="my-3 flex justify-center overflow-x-auto" />;
}

const MENTION_RE = /@([A-Za-z0-9_.-]+)\b/g;
const HAS_MENTION_RE = /@([A-Za-z0-9_.-]+)\b/;

/**
 * Splits text into segments, wrapping @mentions with a highlight span.
 */
function highlightMentions(text: string): React.ReactNode {
  const parts: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  const re = new RegExp(MENTION_RE.source, MENTION_RE.flags);

  while ((match = re.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    parts.push(
      <span
        key={match.index}
        className="inline-flex items-center bg-primary/15 text-primary font-medium rounded px-1 py-0.5 text-[0.85em]"
      >
        @{match[1]}
      </span>,
    );
    lastIndex = re.lastIndex;
  }

  if (lastIndex === 0) return text;
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return <>{parts}</>;
}

/**
 * Attempt to parse a JSON code block as a Plotly chart spec.
 * Returns the parsed data/layout or null.
 */
function tryParsePlotlyJson(
  code: string,
): { data: Record<string, unknown>[]; layout: Record<string, unknown> } | null {
  try {
    const obj = JSON.parse(code);
    if (
      obj &&
      typeof obj === "object" &&
      Array.isArray(obj.data) &&
      obj.layout &&
      typeof obj.layout === "object"
    ) {
      return {
        data: obj.data as Record<string, unknown>[],
        layout: obj.layout as Record<string, unknown>,
      };
    }
  } catch {
    // not valid JSON
  }
  return null;
}

function PreviewBadge({
  icon: Icon,
  label,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
}) {
  return (
    <span className="inline-flex items-center gap-1 align-middle rounded bg-base-200 text-base-content/60 px-1.5 py-0.5 text-xs not-prose">
      <Icon className="h-3 w-3" />
      {label}
    </span>
  );
}

function MarkdownImage({ src, alt, ...props }: React.ComponentPropsWithoutRef<"img">) {
  return (
    <>
      {/* eslint-disable-next-line @next/next/no-img-element -- markdown can include arbitrary remote/data URLs */}
      <img
        src={src}
        alt={alt ?? ""}
        className="max-w-full h-auto rounded border border-base-300 my-2"
        loading="lazy"
        {...props}
      />
    </>
  );
}

/**
 * Fenced blocks without a language arrive as `language-plaintext`; they keep
 * the inline-code styling instead of becoming a `CodeBlock`.
 */
const PLAIN_LANGUAGE = "plaintext";

function fencedLanguage(className: string | undefined): string | null {
  const match = /language-(\w+)/.exec(className ?? "");
  return match && match[1] !== PLAIN_LANGUAGE ? match[1] : null;
}

function InlineCode({ children }: { children?: React.ReactNode }) {
  return <code className="bg-base-200 px-1 py-0.5 rounded text-sm">{children}</code>;
}

function withMentions(children: React.ReactNode): React.ReactNode {
  return React.Children.map(children, (child) => {
    if (typeof child === "string" && HAS_MENTION_RE.test(child)) {
      return highlightMentions(child);
    }
    return child;
  });
}

function MentionParagraph({ children, ...props }: MarkdownComponentProps<"p">) {
  return <p {...props}>{withMentions(children)}</p>;
}

function MentionListItem({ children, ...props }: MarkdownComponentProps<"li">) {
  return <li {...props}>{withMentions(children)}</li>;
}

type PreProps = MarkdownComponentProps<"pre"> & { "data-lang"?: string };

type HeadingTag = "h1" | "h2" | "h3" | "h4" | "h5" | "h6";

/**
 * A heading keeping the anchor `id` the parser gave it (see `createHeadingSlugger`), so a link to
 * `#<slug>` scrolls to it; `scroll-mt-20` keeps it clear of the sticky header.
 */
function anchoredHeading(Tag: HeadingTag) {
  function AnchoredHeading({ children, ...props }: MarkdownComponentProps<HeadingTag>) {
    return (
      <Tag
        {...props}
        className={props.className ? `scroll-mt-20 ${props.className}` : "scroll-mt-20"}
      >
        {children}
      </Tag>
    );
  }
  AnchoredHeading.displayName = `Anchored${Tag.toUpperCase()}`;
  return AnchoredHeading;
}

const previewComponents = {
  img() {
    return <PreviewBadge icon={ImageIcon} label="image" />;
  },
  code({ className, children }) {
    const lang = fencedLanguage(className);
    if (lang === null) return <InlineCode>{children}</InlineCode>;
    if (lang === "mermaid") return <PreviewBadge icon={BarChart3} label="diagram" />;
    if (lang === "json" && tryParsePlotlyJson(String(children))) {
      return <PreviewBadge icon={BarChart3} label="chart" />;
    }
    return <PreviewBadge icon={Code2} label={lang} />;
  },
  pre({ children }) {
    return <>{children}</>;
  },
  p: MentionParagraph,
} satisfies MarkdownComponents;

const markdownComponents = {
  code({ className, children }) {
    const lang = fencedLanguage(className);
    if (lang === null) return <InlineCode>{children}</InlineCode>;

    const codeString = String(children).replace(/\n$/, "");
    if (lang === "mermaid") return <MermaidDiagram code={codeString} />;
    if (lang === "json") {
      const plotly = tryParsePlotlyJson(codeString);
      if (plotly) return <ChatPlotlyChart data={plotly.data} layout={plotly.layout} />;
    }
    return <CodeBlock language={lang}>{codeString}</CodeBlock>;
  },
  // The `code` replacement renders its own block container, so only a fence
  // without a language keeps the `<pre>` the renderer emits.
  pre({ children, "data-lang": lang }: PreProps) {
    return lang === PLAIN_LANGUAGE ? <pre>{children}</pre> : <>{children}</>;
  },
  img: MarkdownImage,
  p: MentionParagraph,
  li: MentionListItem,
  h1: anchoredHeading("h1"),
  h2: anchoredHeading("h2"),
  h3: anchoredHeading("h3"),
  h4: anchoredHeading("h4"),
  h5: anchoredHeading("h5"),
  h6: anchoredHeading("h6"),
} satisfies MarkdownComponents;

/**
 * Loads images the browser cannot fetch from their `src`: paths relative to a
 * file in a workspace, served behind authentication.
 */
export interface MarkdownImageLoader {
  /** Separates the cached images of different sources, e.g. workspaces. */
  cacheKey: string;
  /** The path to load for `src`, or null to leave `src` to the browser. */
  resolve: (src: string) => string | null;
  load: (path: string) => Promise<Blob>;
}

function LoadedImage({
  loader,
  path,
  alt,
  ...props
}: React.ComponentPropsWithoutRef<"img"> & {
  loader: MarkdownImageLoader;
  path: string;
}) {
  const { data, isError } = useQuery({
    queryKey: ["markdown-image", loader.cacheKey, path],
    queryFn: () => loader.load(path),
    staleTime: 60_000,
    retry: false,
  });
  const url = useMemo(() => (data ? URL.createObjectURL(data) : null), [data]);
  useEffect(() => () => (url ? URL.revokeObjectURL(url) : undefined), [url]);

  if (isError) {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-base-200 px-1.5 py-0.5 text-xs text-base-content/60">
        <ImageIcon className="h-3 w-3" />
        {alt || path} (not found)
      </span>
    );
  }
  if (!url) {
    return (
      <span className="loading loading-spinner loading-sm my-2 block" aria-label={alt || path} />
    );
  }
  return (
    <>
      {/* eslint-disable-next-line @next/next/no-img-element -- blob URL of an authenticated workspace image */}
      <img
        src={url}
        alt={alt ?? ""}
        className="max-w-full h-auto rounded border border-base-300 my-2"
        {...props}
      />
    </>
  );
}

export function MarkdownContent({
  content,
  className,
  preview = false,
  imageLoader,
}: {
  content: string;
  className?: string;
  /** Loads relative images, e.g. those next to a Markdown file in a workspace. */
  imageLoader?: MarkdownImageLoader;
  /**
   * Compact preview mode for list views: replaces block-level attachments
   * (images, code blocks, charts, diagrams) with small inline badges so the
   * parent `line-clamp` can truncate the content cleanly.
   */
  preview?: boolean;
}) {
  const components = useMemo(() => {
    if (preview) return previewComponents;
    if (!imageLoader) return markdownComponents;
    return {
      ...markdownComponents,
      img({ src, alt, ...props }: MarkdownComponentProps<"img">) {
        const path = typeof src === "string" ? imageLoader.resolve(src) : null;
        if (path == null) return <MarkdownImage src={src} alt={alt} {...props} />;
        return <LoadedImage loader={imageLoader} path={path} alt={alt} {...props} />;
      },
    } satisfies MarkdownComponents;
  }, [preview, imageLoader]);
  // Parsed once per document with its own slugger, so repeated headings get unique anchors in
  // document order, and a rerender of the same content keeps them.
  const parsed = useMemo(
    () =>
      preview
        ? content
        : parseMarkdown(content, { ...markdownOptions, headingIds: createHeadingSlugger() }),
    [preview, content],
  );

  return (
    <div
      className={`prose prose-sm max-w-none ${
        preview
          ? "prose-p:my-0 prose-headings:my-0 prose-headings:text-sm prose-headings:font-medium prose-ul:my-0 prose-ol:my-0 prose-li:my-0 prose-pre:my-0 prose-img:my-0"
          : ""
      } ${className ?? ""}`}
    >
      <Markdown {...markdownOptions} components={components}>
        {parsed}
      </Markdown>
    </div>
  );
}
