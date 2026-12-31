import { type ReactNode, useId } from "react";

type PluginSectionProps = {
  title: string;
  /** Shown muted beside the title; omitted while it is unknown. */
  count?: number;
  description: string;
  children: ReactNode;
};

/** A titled section of the Plugins tab. */
export function PluginSection({ title, count, description, children }: PluginSectionProps) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="space-y-2">
      <div>
        <h3 id={headingId} className="text-sm font-medium">
          {title}
          {count !== undefined ? (
            <>
              {" "}
              <span className="ml-1 text-xs font-normal text-base-content/60">{count}</span>
            </>
          ) : null}
        </h3>
        <p className="text-xs text-base-content/60">{description}</p>
      </div>
      {children}
    </section>
  );
}

export function PluginSectionEmpty({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-box border border-base-300 bg-base-100 p-4 text-sm text-base-content/60">
      {children}
    </p>
  );
}
