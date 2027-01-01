import openapi from './openapi.json' with { type: 'json' };
import type { OpsOperations } from './schema';

type Operation = keyof OpsOperations;
type RequestBody<K extends Operation> = OpsOperations[K] extends { body: infer Body } ? Body : never;
type Params<K extends Operation> = OpsOperations[K] extends { params: infer Values } ? Values : never;

interface Validator { parse(value: unknown): unknown }
export type ZodFactory = (schema: Record<string, unknown>) => Validator;

type DocumentOperation = {
  operationId: string;
  responses: Record<string, { content: { 'application/json': { schema: object } } }>;
  requestBody?: { content: { 'application/json': { schema: object } } };
};

// FastAPI exports OpenAPI refs. Zod consumes the equivalent JSON Schema refs.
const definitions = JSON.parse(JSON.stringify(openapi.components.schemas).replaceAll(
  '"#/components/schemas/', '"#/$defs/',
)) as Record<string, object>;

function asJsonSchema(schema: object): Record<string, unknown> {
  return { ...JSON.parse(JSON.stringify(schema).replaceAll('"#/components/schemas/', '"#/$defs/')),
    $defs: definitions };
}

const operations = new Map<string, { path: string; method: string; operation: DocumentOperation }>();
for (const [path, methods] of Object.entries(openapi.paths)) {
  for (const [method, operation] of Object.entries(methods)) {
    operations.set(operation.operationId, { path, method: method.toUpperCase(), operation });
  }
}

export function createOpsClient(
  zod: ZodFactory, options: { base?: string; fetch?: typeof fetch } = {},
) {
  const base = options.base ?? '/api/brain';
  const fetcher = options.fetch ?? globalThis.fetch;
  const validators = new Map<string, Validator>();

  function validator(key: string, schema: object): Validator {
    let result = validators.get(key);
    if (!result) {
      result = zod(asJsonSchema(schema));
      validators.set(key, result);
    }
    return result;
  }

  async function request<K extends Operation>(
    name: K, params?: Params<K>, body?: RequestBody<K>, signal?: AbortSignal,
  ): Promise<OpsOperations[K]['result']> {
    const config = operations.get(name);
    if (!config) throw new Error('Unknown Oracle operation.');
    const path = config.path.replace(/\{(\w+)\}/g, (_, key: string) => {
      const value = (params as Record<string, string> | undefined)?.[key];
      if (!value || value === '.' || value === '..' || /[\\/]/.test(value)) {
        throw new Error('Enter a valid work code.');
      }
      return encodeURIComponent(value);
    });
    const schema = config.operation.requestBody?.content['application/json'].schema;
    const payload = schema ? validator(`${name}:input`, schema).parse(body) : undefined;
    const response = await fetcher(`${base}${path}`, {
      method: config.method,
      cache: 'no-store',
      signal,
      headers: payload === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: payload === undefined ? undefined : JSON.stringify(payload),
    });
    if (!response.ok) throw new Error('Oracle could not complete the request. Please try again.');
    const output = config.operation.responses['200']?.content['application/json'].schema;
    if (!output) throw new Error('Missing Oracle response contract.');
    return validator(`${name}:output`, output).parse(await response.json()) as OpsOperations[K]['result'];
  }

  return {
    answer: (body: RequestBody<'answer'>, signal?: AbortSignal) => request('answer', undefined, body, signal),
    needsAttention: (signal?: AbortSignal) => request('needsAttention', undefined, undefined, signal),
    followWork: (code: string, signal?: AbortSignal) => request('followWork', { code }, undefined, signal),
    patterns: (signal?: AbortSignal) => request('patterns', undefined, undefined, signal),
    correctBelief: (claimVersionId: string, body: RequestBody<'correctBelief'>, signal?: AbortSignal) =>
      request('correctBelief', { claim_version_id: claimVersionId }, body, signal),
  };
}

export type OpsClient = ReturnType<typeof createOpsClient>;

