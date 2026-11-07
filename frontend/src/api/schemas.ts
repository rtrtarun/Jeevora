import { z } from 'zod';

// Validated at the edge: a response that does not match is an error the screen can show, not a crash in a render.
export const caseViewSchema = z.object({
  id: z.string(),
  syntheticPatientId: z.string(),
  status: z.string(),
  overdue: z.boolean(),
  escalationLevel: z.number(),
  closureStatus: z.string(),
  flagReasons: z.array(z.string()),
  availableActions: z.array(z.string()),
  version: z.number(),
}).loose();

export const pageSchema = <T extends z.ZodType>(item: T) =>
  z.object({ items: z.array(item), page: z.number(), size: z.number(), total: z.number() });

export const caseViewPageSchema = pageSchema(caseViewSchema);

export class ResponseShapeError extends Error {}

export function parseResponse<T extends z.ZodType>(schema: T, value: unknown, what: string): z.output<T> {
  const result = schema.safeParse(value);
  if (!result.success) {
    const where = result.error.issues[0]?.path.join('.') || 'response';
    throw new ResponseShapeError(`Unexpected ${what} from the server (${where})`);
  }
  return result.data;
}
