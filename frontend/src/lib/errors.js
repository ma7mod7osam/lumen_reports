// Copyright (c) 2026 Lumen Solutions. All rights reserved.
// SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
// Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.
import { t } from '@/lib/i18n'

// What a browser says when no answer came back at all: Chrome, Firefox and
// Safari in that order. They are written for a developer's console, and one of
// them reached an auditor's screen as the whole explanation.
const NO_ANSWER = /^(failed to fetch|networkerror when attempting|load failed|network request failed|the network connection was lost)/i

/**
 * The one line worth showing a person, out of a failure in whichever shape it
 * arrives: an error thrown by frappe-ui, the raw JSON body of a fetch, or a
 * request that never reached the server.
 */
export function readable(failure, fallback = '') {
  const said = message(failure)
  if (NO_ANSWER.test(said)) return t('The server could not be reached. Check your connection, then try again.')
  return said ? t(said) : fallback
}

function message(failure) {
  const strip = (text) => String(text || '').replace(/<[^>]+>/g, '').trim()

  if (typeof failure === 'string') return strip(failure)
  if (Array.isArray(failure?.messages) && failure.messages.length) return strip(failure.messages[0])
  try {
    const messages = JSON.parse(failure?._server_messages || '[]')
    if (messages.length) return strip(JSON.parse(messages[0]).message)
  } catch {
    /* not a server-message payload */
  }
  return strip(failure?.exception || failure?.message)
}

/** A failed fetch() as something readable() understands. */
export async function failureOf(response) {
  try {
    return await response.json()
  } catch {
    return { message: '' } // an error page rather than JSON
  }
}
