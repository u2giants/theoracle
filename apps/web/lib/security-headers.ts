// Browser protection headers for every reply (#2084). Set here only, through
// next.config.ts. Oracle may be framed by itself alone; Oracle framing the POP
// Admin portal is not affected. Scripts and styles are deliberately not limited.
export const SECURITY_HEADERS = [
  {
    source: '/:path*',
    headers: [
      {
        key: 'Content-Security-Policy',
        value: "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
      },
      { key: 'X-Frame-Options', value: 'SAMEORIGIN' },
      { key: 'X-Content-Type-Options', value: 'nosniff' },
      { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
    ],
  },
];
