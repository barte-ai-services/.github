import { z } from 'zod'

export const auth = z.object({
  type: z.literal('api_key'),
  label: z.string(),
})
