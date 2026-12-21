import { describe, expect, it } from 'vitest'

import { buildExecutionWsUrl, isWsAuthCloseCode } from '@/utils/auth'

describe('buildExecutionWsUrl', () => {
  const location = { protocol: 'http:', host: 'localhost:8888' }

  it('builds the current execution endpoint with an encoded JWT query parameter', () => {
    expect(buildExecutionWsUrl('EXEC-20261124-001', 'header.payload.signature', location)).toBe(
      'ws://localhost:8888/ws/execution/EXEC-20261124-001?token=header.payload.signature',
    )
  })

  it('uses wss and encodes path/query values for HTTPS deployments', () => {
    expect(buildExecutionWsUrl('EXEC/1 ?', 'a+b/c=', { protocol: 'https:', host: 'ippbx.example' })).toBe(
      'wss://ippbx.example/ws/execution/EXEC%2F1%20%3F?token=a%2Bb%2Fc%3D',
    )
  })

  it('returns null when the batch id or token is missing', () => {
    expect(buildExecutionWsUrl('', 'token', location)).toBeNull()
    expect(buildExecutionWsUrl('EXEC-1', null, location)).toBeNull()
    expect(buildExecutionWsUrl('EXEC-1', '   ', location)).toBeNull()
  })

  it('recognizes authentication close codes without treating network drops as expiry', () => {
    expect(isWsAuthCloseCode(1008)).toBe(true)
    expect(isWsAuthCloseCode(403)).toBe(true)
    expect(isWsAuthCloseCode(4401)).toBe(true)
    expect(isWsAuthCloseCode(1006)).toBe(false)
  })
})
