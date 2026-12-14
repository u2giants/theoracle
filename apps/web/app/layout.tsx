import type { Metadata } from 'next';
import './globals.css';
import { ViewAsBanner } from './_components/view-as-banner';

export const metadata: Metadata = {
  title: 'The Oracle',
  description: 'AI-powered Enterprise Knowledge Graph for POP Creations / Spruce Line',
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-background font-sans antialiased">
        <ViewAsBanner>{children}</ViewAsBanner>
      </body>
    </html>
  );
}
