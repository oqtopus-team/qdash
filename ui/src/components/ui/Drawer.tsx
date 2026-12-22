import type { ComponentProps, ComponentPropsWithoutRef, ElementRef } from "react";
import { forwardRef, useRef } from "react";

import { twMerge } from "tailwind-merge";
import { Drawer as DrawerPrimitive } from "vaul";

type DrawerProps = ComponentProps<typeof DrawerPrimitive.Root>;

/**
 * Bottom sheet that the user can also swipe down to dismiss. It is a modal Radix dialog
 * underneath: focus moves into it on open, stays trapped while it is open, and Escape or an
 * outside press closes it.
 */
export function Drawer({ autoFocus = true, ...props }: DrawerProps) {
  return <DrawerPrimitive.Root autoFocus={autoFocus} {...props} />;
}

// vaul's injected styles are unlayered, so the reduced-motion overrides must be important to
// beat them from Tailwind's utility layer.
const REDUCED_MOTION_CLASS = "motion-reduce:animate-none! motion-reduce:transition-none!";

const SIDE_CLASS = {
  bottom:
    "inset-x-0 top-auto bottom-0 mx-auto max-h-[calc(100dvh-env(safe-area-inset-top)-3rem)] w-full rounded-t-[var(--radius-box)] rounded-b-none border-b-0 pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)]",
  right:
    "inset-y-0 right-0 left-auto h-dvh w-[min(40rem,calc(100vw-3rem))] rounded-l-[var(--radius-box)] rounded-r-none border-r-0 pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)] pr-[env(safe-area-inset-right)]",
} as const;

/**
 * The sheet itself, portalled over a backdrop. Pass `aria-describedby={undefined}` when it has
 * no `DrawerDescription`.
 *
 * `side` places it on the bottom edge (the default) or the right edge; pass the same edge to
 * `Drawer` as `direction` so the swipe to dismiss follows it.
 *
 * Focus returns to the element that had it when the sheet opened, even when that element is
 * not a `Drawer.Trigger` (for example a tab bar button that sets `open` itself).
 */
export const DrawerContent = forwardRef<
  ElementRef<typeof DrawerPrimitive.Content>,
  ComponentPropsWithoutRef<typeof DrawerPrimitive.Content> & { side?: keyof typeof SIDE_CLASS }
>(({ className, children, onOpenAutoFocus, onCloseAutoFocus, side = "bottom", ...props }, ref) => {
  const openerRef = useRef<HTMLElement | null>(null);
  return (
    <DrawerPrimitive.Portal>
      <DrawerPrimitive.Overlay
        className={twMerge("fixed inset-0 z-[1200] bg-black/40", REDUCED_MOTION_CLASS)}
      />
      <DrawerPrimitive.Content
        ref={ref}
        // Radix makes the rest of the page inert but does not announce that; mark it modal.
        aria-modal="true"
        onOpenAutoFocus={(event) => {
          // Radix runs this before moving focus, so the opener still holds it.
          openerRef.current =
            document.activeElement instanceof HTMLElement ? document.activeElement : null;
          onOpenAutoFocus?.(event);
        }}
        onCloseAutoFocus={(event) => {
          onCloseAutoFocus?.(event);
          const opener = openerRef.current;
          openerRef.current = null;
          if (!event.defaultPrevented && opener?.isConnected) {
            event.preventDefault();
            opener.focus();
          }
        }}
        className={twMerge(
          "fixed z-[1200] flex flex-col border border-base-content/10 bg-base-100 text-base-content outline-none",
          SIDE_CLASS[side],
          REDUCED_MOTION_CLASS,
          className,
        )}
        {...props}
      >
        {/* Drag bar: a visual cue that the sheet can be swiped down. */}
        {side === "bottom" && (
          <div
            aria-hidden="true"
            className="mx-auto mt-2 h-1 w-10 shrink-0 rounded-full bg-base-content/20"
          />
        )}
        {children}
      </DrawerPrimitive.Content>
    </DrawerPrimitive.Portal>
  );
});
DrawerContent.displayName = "DrawerContent";

export const DrawerTitle = forwardRef<
  ElementRef<typeof DrawerPrimitive.Title>,
  ComponentPropsWithoutRef<typeof DrawerPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DrawerPrimitive.Title
    ref={ref}
    className={twMerge("text-sm font-medium", className)}
    {...props}
  />
));
DrawerTitle.displayName = "DrawerTitle";

export const DrawerDescription = forwardRef<
  ElementRef<typeof DrawerPrimitive.Description>,
  ComponentPropsWithoutRef<typeof DrawerPrimitive.Description>
>(({ className, ...props }, ref) => (
  <DrawerPrimitive.Description
    ref={ref}
    className={twMerge("text-xs text-base-content/60", className)}
    {...props}
  />
));
DrawerDescription.displayName = "DrawerDescription";
