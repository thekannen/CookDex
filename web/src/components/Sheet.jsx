import React from "react";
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
  children,
  ...contentProps
}) {
  // Radix links a Description on its own; without one, say there is none.
  const describedBy = description ? {} : { "aria-describedby": contentProps["aria-describedby"] };
  const close = closeButton ? (
    <Dialog.Close className={CLOSE_CLASS[closeButton] || CLOSE_CLASS.small} aria-label="Close">
      <Icon name="x" />
    </Dialog.Close>
  ) : null;
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="sheet-overlay" />
        <Dialog.Content className={`review-sheet ${className}`.trim()} {...contentProps} {...describedBy}>
          <header className="review-sheet-head">
            {head || (
              <div>
                <Dialog.Title className="review-sheet-title">{title}</Dialog.Title>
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
          {footer ? <footer className={`review-sheet-foot ${footerClassName}`.trim()}>{footer}</footer> : null}
          {after}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

Sheet.Title = Dialog.Title;
Sheet.Description = Dialog.Description;
Sheet.Close = Dialog.Close;
