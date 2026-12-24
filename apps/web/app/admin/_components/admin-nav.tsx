'use client';

// Grouped admin nav with active-page highlighting.
//
// Items are organized into four logical groups (People → Activity →
// Knowledge → Operations), separated by thin dividers. The flat list was
// just-add-newest order which had become a wall of unrelated links.
//
// Active state is detected via usePathname so we need this to be a client
// component. The auth guard still runs server-side in the layout wrapper.

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { cn } from '@/lib/utils';

interface NavItem {
  href: string;
  label: string;
}
interface NavGroup {
  label: string;
  items: NavItem[];
}

// Order within each group is the order admins traverse them, not alphabetical.
const GROUPS: NavGroup[] = [
  {
    label: 'People',
    items: [
      { href: '/admin/employees', label: 'Employees' },
      { href: '/admin/users-roles', label: 'Users & Roles' },
      { href: '/admin/view-as', label: 'View as' },
    ],
  },
  {
    label: 'AI',
    items: [{ href: '/admin/ai-settings', label: 'AI Settings' }],
  },
];

const EXTERNAL_LINKS = [
  {
    href: '/map',
    label: '↗ Company Map',
    external: false,
    title: 'Go to chat rooms (leaves admin)',
  },
] as const;

function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(href + '/');
}

export function AdminNav() {
  const pathname = usePathname();
  return (
    <nav className="flex flex-wrap items-baseline gap-x-3 gap-y-2 text-sm">
      {GROUPS.map((group, gi) => (
        <div key={group.label} className="flex items-baseline gap-3">
          {gi > 0 && (
            <span
              aria-hidden
              className="self-center h-4 w-px bg-border/70"
            />
          )}
          <span
            className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/60 select-none"
            title={`${group.label} section`}
          >
            {group.label}
          </span>
          <div className="flex items-baseline gap-2.5">
            {group.items.map((item) => {
              const active = isActive(pathname, item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={cn(
                    'transition-colors',
                    active
                      ? 'font-semibold text-foreground'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                  aria-current={active ? 'page' : undefined}
                >
                  {item.label}
                </Link>
              );
            })}
          </div>
        </div>
      ))}
      {EXTERNAL_LINKS.map((link) => (
        <span key={link.href} className="inline-flex items-baseline gap-3">
          <span
            aria-hidden
            className="self-center h-4 w-px bg-border/70"
          />
          {link.external ? (
            <a
              href={link.href}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium text-foreground hover:text-foreground/70"
              title={link.title}
            >
              {link.label}
            </a>
          ) : (
            <Link
              href={link.href}
              className="font-medium text-foreground hover:text-foreground/70"
              title={link.title}
            >
              {link.label}
            </Link>
          )}
        </span>
      ))}
    </nav>
  );
}
