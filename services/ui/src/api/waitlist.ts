import { api } from './client'
import type { WaitlistInviteResult, WaitlistJoinRequest, WaitlistList } from '../types'

/** Field maxima from `api.waitlist v1`; the server trims before it counts. */
export const WAITLIST_MAX = { email: 254, name: 100, institution: 200, field_of_study: 100 } as const

export const waitlistApi = {
  /** Public. Always `202 {status: "received"}` for a valid body, new or not. */
  join: (data: WaitlistJoinRequest) => api.post<{ status: 'received' }>('/waitlist', data),

  /** Public. Always 202, whether or not the address is listed. */
  requestRemoval: (data: { email: string; website: string }) =>
    api.post<{ status: 'received' }>('/waitlist/removal-requests', data),

  adminList(params?: {
    status?: 'waiting' | 'invited'
    removal_requested?: boolean
    offset?: number
    limit?: number
  }): Promise<WaitlistList> {
    const qs = new URLSearchParams()
    if (params?.status) qs.set('status', params.status)
    if (params?.removal_requested !== undefined) qs.set('removal_requested', String(params.removal_requested))
    if (params?.offset !== undefined) qs.set('offset', String(params.offset))
    if (params?.limit !== undefined) qs.set('limit', String(params.limit))
    const s = qs.toString()
    return api.get<WaitlistList>(`/admin/waitlist${s ? `?${s}` : ''}`)
  },

  invite: (id: string) =>
    api.post<WaitlistInviteResult>(`/admin/waitlist/${encodeURIComponent(id)}/invite`, {}),

  remove: (id: string) => api.delete(`/admin/waitlist/${encodeURIComponent(id)}`),
}
