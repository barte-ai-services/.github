import { z } from 'zod'

export const auth = z.object({
  type: z.literal('api_key'),
  type: z.literal('oauth_device'),
})
