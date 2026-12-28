import * as DialogPrimitive from "@radix-ui/react-dialog";
import type { ComponentPropsWithoutRef, ElementRef } from "react";
import { forwardRef, useCallback, useState } from "react";
import { twMerge } from "tailwind-merge";

import { PortalContainerContext } from "@/components/ui/portalContainer";

function mergeClassNames(...classNames: Array<string | undefined>): string {
  return twMerge(...classNames);
}

export const Dialog = DialogPrimitive.Root;

const DialogOverlay = forwardRef<
  ElementRef<typeof DialogPrimitive.Overlay>,
  ComponentPropsWithoutRef<typeof DialogPrimitive.Overlay>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Overlay
    ref={ref}
    className={mergeClassNames(
      "fixed inset-0 z-[1200] bg-black/40 data-[state=open]:animate-overlay-in data-[state=closed]:animate-overlay-out",
      className,
    )}
    {...props}
  />
));
DialogOverlay.displayName = DialogPrimitive.Overlay.displayName;

interface DialogContentProps extends ComponentPropsWithoutRef<typeof DialogPrimitive.Content> {
  /** Classes merged into the backdrop, e.g. a lighter tint or an entrance animation. */
  overlayClassName?: string;
}

/** The modal panel with its backdrop; popups rendered inside it portal into the panel. */
export const DialogContent = forwardRef<
  ElementRef<typeof DialogPrimitive.Content>,
  DialogContentProps
>(({ className, overlayClassName, children, ...props }, ref) => {
  const [content, setContent] = useState<ElementRef<typeof DialogPrimitive.Content> | null>(null);
  /** Keeps the panel element for descendant popups and passes it on to the forwarded ref. */
  const setContentRef = useCallback(
    (node: ElementRef<typeof DialogPrimitive.Content> | null) => {
      setContent(node);
      if (typeof ref === "function") ref(node);
      else if (ref) ref.current = node;
    },
    [ref],
  );

  return (
    <DialogPrimitive.Portal>
      <DialogOverlay className={overlayClassName} />
      <DialogPrimitive.Content
        ref={setContentRef}
        // Radix makes the rest of the page inert but does not announce that; mark the dialog modal.
        aria-modal="true"
        className={mergeClassNames(
          "fixed left-1/2 top-1/2 z-[1200] max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-[var(--radius-box)] border border-base-content/10 bg-base-100 p-6 text-base-content shadow-2xl data-[state=open]:animate-dialog-in data-[state=closed]:animate-dialog-out",
          className,
        )}
        {...props}
      >
        <PortalContainerContext.Provider value={content}>
          {children}
        </PortalContainerContext.Provider>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
});
DialogContent.displayName = DialogPrimitive.Content.displayName;

export const DialogTitle = forwardRef<
  ElementRef<typeof DialogPrimitive.Title>,
  ComponentPropsWithoutRef<typeof DialogPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Title
    ref={ref}
    className={mergeClassNames("font-medium text-sm", className)}
    {...props}
  />
));
DialogTitle.displayName = DialogPrimitive.Title.displayName;

export const DialogDescription = forwardRef<
  ElementRef<typeof DialogPrimitive.Description>,
  ComponentPropsWithoutRef<typeof DialogPrimitive.Description>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Description ref={ref} className={className} {...props} />
));
DialogDescription.displayName = DialogPrimitive.Description.displayName;
