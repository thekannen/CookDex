import React, { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";

import Icon from "./Icon";

const CLOSE_CLASS = { small: "ghost small", icon: "ghost icon-btn" };

// The side sheet every feature uses: a Radix dialog with an overlay, a head
// (title, optional description, close button), a scrolling body and an
// optional footer. Extra props go to Dialog.Content (onInteractOutside...).
//
// - head replaces the default title block, for sheets with their own layout;
//   it must still contain a <Sheet.Title>.
// - headSide sits beside the close button.
// - closeButton: "small" (default), "icon", or false for none.
// - after renders below the footer. A sheet without children has no body.
// - dirty: an edit is in progress, so a click outside or Escape doesn't throw
//   it away; the footer says why (dirtyNote) and Cancel or Close still does.
export default function Sheet({
  open = true,
  onOpenChange,
  className = "",
  title,
  description,
  head,
  headSide,
  closeButton = "small",
  bodyClassName = "",
  footer,
  footerClassName = "",
  after,
  dirty = false,
  dirtyNote = "You have unsaved changes. Save them, or Cancel to discard them.",
  children,
  "aria-describedby": describedBy,
  ...contentProps
}) {
  const [kept, setKept] = useState(false);
  const keep = (event) => {
    if (!dirty) return;
    event.preventDefault();
    setKept(true);
  };
  const close = closeButton ? (
    <Dialog.Close className={CLOSE_CLASS[closeButton] || CLOSE_CLASS.small} aria-label="Close">
      <Icon name="x" />
    </Dialog.Close>
  ) : null;
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="sheet-overlay" />
        <Dialog.Content
          className={`review-sheet ${className}`.trim()}
          // Radix links a Description on its own; without one, say there is none.
          aria-describedby={description ? undefined : describedBy}
          onInteractOutside={keep}
          onEscapeKeyDown={keep}
          {...contentProps}
        >
          <header className="review-sheet-head">
            {head || (
              <div>
                <Sheet.Title>{title}</Sheet.Title>
                {description ? <Dialog.Description className="muted">{description}</Dialog.Description> : null}
              </div>
            )}
            {headSide ? (
              <div className="run-sheet-head-side">
                {headSide}
                {close}
              </div>
            ) : (
              close
            )}
          </header>
          {children != null ? <div className={`review-sheet-body ${bodyClassName}`.trim()}>{children}</div> : null}
          {footer ? (
            <footer className={`review-sheet-foot ${footerClassName}`.trim()}>
              {kept && dirty ? <span className="muted tiny" role="status">{dirtyNote}</span> : null}
              {footer}
            </footer>
          ) : null}
          {after}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

// A sheet title with the usual look, for custom heads.
Sheet.Title = function SheetTitle({ className = "review-sheet-title", ...props }) {
  return <Dialog.Title className={className} {...props} />;
};
Sheet.Description = Dialog.Description;
Sheet.Close = Dialog.Close;
