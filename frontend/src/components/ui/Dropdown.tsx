import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

/* Tooltip: CSS-driven, appears on hover AND keyboard focus. */

export function Tooltip({
  label,
  children,
  position = "top",
}: {
  label: string;
  children: ReactNode;
  position?: "top" | "bottom" | "left" | "right";
}): React.JSX.Element {
  return (
    <span className={["tl-tooltip", `tl-tooltip-${position}`].join(" ")} data-tip={label} tabIndex={0}>
      {children}
    </span>
  );
}

/* Dropdown: accessible menu with Escape/outside-click dismissal. */

export interface DropdownItem {
  id: string;
  label: string;
  description?: string;
  danger?: boolean;
  disabled?: boolean;
}

export function Dropdown({
  trigger,
  items,
  onSelect,
  label,
  align = "end",
}: {
  trigger: ReactNode;
  items: DropdownItem[];
  onSelect: (id: string) => void;
  label: string;
  align?: "start" | "end";
}): React.JSX.Element {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  function menuItems(): HTMLButtonElement[] {
    return Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>(
        '[role="menuitem"]:not(:disabled)',
      ) ?? [],
    );
  }

  function closeAndRestoreFocus(): void {
    setOpen(false);
    triggerRef.current?.focus();
  }

  useEffect(() => {
    if (!open) return;
    function onPointerDown(event: PointerEvent): void {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  function onTriggerKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>): void {
    if (event.key === "Enter" || event.key === " " || event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const focusLast = event.key === "ArrowUp";
      setOpen(true);
      // Focus the first (or last) enabled menuitem after the menu mounts.
      requestAnimationFrame(() => {
        const items = menuItems();
        (focusLast ? items[items.length - 1] : items[0])?.focus();
      });
    }
  }

  function onMenuKeyDown(event: ReactKeyboardEvent<HTMLDivElement>): void {
    const items = menuItems();
    const index = items.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "Escape") {
      event.preventDefault();
      closeAndRestoreFocus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (items.length === 0) return;
      const delta = event.key === "ArrowDown" ? 1 : -1;
      items[(index + delta + items.length) % items.length]?.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      items[0]?.focus();
    } else if (event.key === "End") {
      event.preventDefault();
      items[items.length - 1]?.focus();
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  }

  return (
    <div className="tl-dropdown" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={label}
        className="tl-dropdown-trigger"
        onClick={() => setOpen((value) => !value)}
        onKeyDown={onTriggerKeyDown}
      >
        {trigger}
      </button>
      {open ? (
        <div
          id={menuId}
          ref={menuRef}
          role="menu"
          aria-label={label}
          className={["tl-menu", `tl-menu-${align}`].join(" ")}
          onKeyDown={onMenuKeyDown}
        >
          {items.map((item) => (
            <button
              key={item.id}
              role="menuitem"
              type="button"
              disabled={item.disabled}
              className={["tl-menu-item", item.danger ? "tl-menu-item-danger" : ""].join(" ")}
              onClick={() => {
                setOpen(false);
                onSelect(item.id);
              }}
            >
              <span className="tl-menu-label">{item.label}</span>
              {item.description ? <span className="tl-menu-desc">{item.description}</span> : null}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
