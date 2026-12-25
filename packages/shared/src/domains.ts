// Org-unit departments. Distinct from KNOWLEDGE_DOMAINS (subject areas the AI
// tags content with). Departments are an org chart concept: who an employee
// reports through, who owns a clarification request, who is paged when a
// claim needs human input. Mirrored in packages/db schema as the `department`
// Postgres enum, with per-row metadata (display label, head) on the
// `departments` table.
//
// Adding/removing a value requires: (1) edit this const, (2) ALTER TYPE
// department ADD VALUE … in a new hand-written SQL migration, (3) INSERT the
// matching row into the `departments` metadata table. Renaming the display
// label or changing the head is a one-click admin action — no code change.
export const DEPARTMENTS = [
  'sales',
  'design',
  'licensing',
  'production',
  'logistics',
  'operations',
  'administrative',
  'management',
  'sourcing',
] as const;

export type Department = (typeof DEPARTMENTS)[number];

export const AUTH_PROVIDERS = [
  'microsoft',
  'google',
  'authentik',
  // Dev-only stub provider (Supabase email magic-link).
  // See DECISIONS.md D1.auth — replace with real provider wiring in production.
  'magic_link_dev',
] as const;

export type AuthProvider = (typeof AUTH_PROVIDERS)[number];

// ===========================================================================
// R3.5 — Three-layer knowledge taxonomy
//
// Layer 1: top-level domains (text PK in `knowledge_top_domains`; this list is
// the seed source of truth).
// Layer 2: sub-topics (auto-discovered, NOT predeclared here).
// Layer 3: orthogonal entity tags (entity_type values below).
//
// Per docs/oracle/07-knowledge-segmentation.md.
// ===========================================================================

/**
 * Entity types in the canonical entity registry.
 *
 * - `licensor` is a first-class type distinct from `vendor` — Disney, Marvel,
 *   Star Wars, NBCUniversal, Warner Bros, etc. govern approvals and brand
 *   rules, not capacity or freight.
 * - Operating vendors are split into specific sub-types so factory questions
 *   don't surface freight material and vice versa. `vendor` itself is the
 *   residual bucket.
 */
export const ENTITY_TYPES = [
  'system',
  'customer',
  'licensor',
  'factory',
  'freight_provider',
  'testing_lab',
  'packaging_supplier',
  'service_provider',
  'vendor',
  'person',
  'sku_or_product_line',
  'process_stage',
  'department',
  'geography',
  'document_class',
] as const;
export type EntityType = (typeof ENTITY_TYPES)[number];

// Supported content/reader languages for the bilingual claim layer.
// 'en' = English; 'zh-CN' = Simplified Chinese (mainland). See china_imp.md.
// Stored in claims.source_lang, employees.locale, and claim_translations.lang.
// (Brain synthesis is English-only, so it is not localized.) Add new variants
// here (e.g. 'zh-TW') without a migration — the columns are varchar(12).
export const SUPPORTED_LOCALES = ['en', 'zh-CN'] as const;
export type SupportedLocale = (typeof SUPPORTED_LOCALES)[number];
export const DEFAULT_LOCALE: SupportedLocale = 'en';

export function isSupportedLocale(value: unknown): value is SupportedLocale {
  return typeof value === 'string' && (SUPPORTED_LOCALES as readonly string[]).includes(value);
}

/** Normalize an arbitrary stored/string value to a SupportedLocale, defaulting to 'en'. */
export function coerceLocale(value: unknown): SupportedLocale {
  return isSupportedLocale(value) ? value : DEFAULT_LOCALE;
}
