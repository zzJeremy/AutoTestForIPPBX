# 场景矩阵覆盖报告

- 矩阵版本：1
- 矩阵摘要：`103da86a75ec`
- 用例：169（已映射 81，未映射 88，需拆分 120）
- 呼叫单元格：92/211（43.6%）
- 信令场景：9/9
- 路由场景：9/9

## 缺失呼叫单元格

| 路径 | 流程 | 必需观察点 |
|---|---|---|
| `local.fxs_ip` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr |
| `local.fxs_ip` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr |
| `local.fxs_ip` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_unregistered` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.fxs_ip` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow, alarm |
| `local.fxs_ip` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr |
| `local.ip_fxs` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr |
| `local.ip_fxs` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `local.ip_fxs` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow, alarm |
| `local.ip_fxs` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.digital_fxs.inbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow, alarm |
| `trunk.digital_fxs.inbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_digital.outbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow, alarm |
| `trunk.ip_digital.outbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_unregistered` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.digital_ip.inbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow, alarm |
| `trunk.digital_ip.inbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_fxs.inbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow, alarm |
| `trunk.sip_fxs.inbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_sip.outbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.ip_sip.outbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_unregistered` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.sip_ip.inbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow, alarm |
| `trunk.sip_ip.inbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_sip, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr |
| `trunk.fxs_fxo.outbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr |
| `trunk.fxs_fxo.outbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxs_fxo.outbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow, alarm |
| `trunk.fxs_fxo.outbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr |
| `trunk.fxo_fxs.inbound` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr |
| `trunk.fxo_fxs.inbound` | `abnormal.caller_cancel_ringing` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.caller_abort_dialing` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_unallocated` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_no_answer` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `trunk.fxo_fxs.inbound` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow, alarm |
| `trunk.fxo_fxs.inbound` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_circuit, user_state, cdr, signaling_flow |
| `transit.sip_digital` | `normal.caller_hangup` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |
| `transit.sip_digital` | `normal.callee_hangup` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |
| `transit.sip_digital` | `abnormal.callee_busy` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |
| `transit.sip_digital` | `abnormal.callee_reject` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |
| `transit.sip_digital` | `abnormal.callee_dnd` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |
| `transit.sip_digital` | `abnormal.callee_absent` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |
| `transit.sip_digital` | `abnormal.callee_blocked` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow, alarm |
| `transit.sip_digital` | `abnormal.call_restricted` | ringing, calling_line_id, media, release_media, release_circuit, release_sip, cdr, signaling_flow |

## 缺失信令场景

- 无

## 缺失路由场景

- 无

## 需人工复核/拆分的用例

- `TC-PBXMGT-007`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-008`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-009`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-010`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-011`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-012`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-014`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_dnd'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-020`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-021`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-022`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-023`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-024`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-025`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-027`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_dnd'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-031`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-033`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-034`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-035`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-036`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-037`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-039`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_dnd'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-047`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-048`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-002`：paths=['local.ip_ip'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-003`：paths=['local.ip_ip'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-004`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-005`：paths=['local.ip_ip'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-006`：paths=['trunk.ip_sip.outbound'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted'] signaling=[] routing=[]；
- `TC-PBXCALL-007`：paths=['trunk.ip_sip.outbound'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-008`：paths=['trunk.ip_sip.outbound'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-009`：paths=['trunk.fxs_sip.outbound'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-010`：paths=['trunk.fxs_sip.outbound'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXCALL-011`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXCALL-012`：paths=['local.ip_ip'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；
- `TC-PBXCALL-013`：paths=['local.ip_ip'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；
- `TC-PBXCALL-014`：paths=['trunk.fxs_digital.outbound'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=['sig.digital.outbound'] routing=[]；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXCALL-015`：paths=['trunk.fxs_digital.outbound'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=['sig.digital.outbound'] routing=[]；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXCALL-016`：paths=['trunk.fxs_sip.outbound'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；
- `TC-PBXCALL-017`：paths=['transit.digital_sip'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=['sig.transit.digital_to_sip'] routing=[]；
- `TC-PBXTRK-001`：paths=[] flows=[] signaling=[] routing=['route.number.delete_prefix', 'route.number.delete_suffix', 'route.number.add_prefix', 'route.number.add_suffix', 'route.number.match_priority']；
- `TC-PBXTRK-002`：paths=['local.ip_ip'] flows=[] signaling=[] routing=['route.prefix.select']；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-003`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.prefix.select', 'route.overflow']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-004`：paths=[] flows=[] signaling=[] routing=['route.prefix.select', 'route.overflow', 'route.load_share']；
- `TC-PBXTRK-005`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.permission']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-007`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=['sig.link.changeover'] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-008`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-009`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-010`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXSUP-001`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-002`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-003`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXSUP-004`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-005`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer', 'abnormal.callee_dnd'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXSUP-006`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-007`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-008`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-009`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer', 'abnormal.callee_reject'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXSUP-011`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_absent'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXSUP-012`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-013`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-014`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-015`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXSUP-016`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXSUP-017`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_busy', 'abnormal.callee_dnd', 'abnormal.callee_absent'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXVAS-001`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXVAS-002`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_busy', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXVAS-003`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXVAS-004`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXVAS-005`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_busy', 'abnormal.callee_no_answer', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXVAS-006`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXVAS-007`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXVAS-008`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_busy', 'abnormal.callee_no_answer', 'abnormal.callee_reject', 'abnormal.callee_dnd', 'abnormal.callee_unregistered', 'abnormal.callee_absent', 'abnormal.callee_blocked', 'abnormal.call_restricted', 'normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；流程 abnormal.callee_unregistered 不适用于已识别路径的被叫类型
- `TC-PBXAUX-001`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXAUX-002`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-005`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_unallocated', 'abnormal.callee_no_answer', 'abnormal.callee_dnd', 'abnormal.call_restricted'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXAUX-010`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-012`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-015`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-051`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-052`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-053`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.prefix.select']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-054`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-055`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-056`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.prefix.select']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-057`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-058`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-059`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-062`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-063`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-064`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-065`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-066`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.prefix.select', 'route.permission']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-067`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-068`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-069`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-070`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-071`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-072`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXMGT-073`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-074`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-075`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-076`：paths=['local.ip_ip'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-077`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.permission']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-078`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-079`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXMGT-080`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-081`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXROUTE-001`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.overflow']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXROUTE-002`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.prefix.select', 'route.permission']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXROUTE-003`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.permission']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXROUTE-004`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-011`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-012`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-013`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXATND-001`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXATND-003`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXSEC-001`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXSEC-002`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXSEC-003`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXTOOL-001`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXTOOL-002`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXTOOL-003`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXALM-001`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXALM-002`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXALM-003`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXMGT-082`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXAUX-016`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-017`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-019`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-020`：paths=['local.ip_ip'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-021`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-022`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXAUX-023`：paths=['local.fxs_fxs.same_board'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-024`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-027`：paths=['local.ip_ip'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-028`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-029`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-030`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-031`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-038`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-040`：paths=['local.fxs_fxs.same_board'] flows=[] signaling=[] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-041`：paths=['trunk.fxs_digital.outbound'] flows=[] signaling=['sig.digital.outbound'] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-045`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-047`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXAUX-050`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['normal.caller_hangup', 'normal.callee_hangup'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXAUX-051`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-052`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-053`：paths=[] flows=[] signaling=[] routing=[]；未命中任何固定场景
- `TC-PBXAUX-055`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-056`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXAUX-057`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=[] signaling=[] routing=['route.overflow']；FXS-FXS 未注明板内/板间，需人工确认或拆成两条；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-014`：paths=['trunk.fxs_digital.outbound'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_no_answer'] signaling=['sig.digital.outbound'] routing=[]；
- `TC-PBXTRK-015`：paths=['trunk.fxs_digital.outbound'] flows=['abnormal.callee_no_answer'] signaling=['sig.digital.outbound', 'sig.release.caller_control'] routing=[]；
- `TC-PBXTRK-016`：paths=['trunk.fxs_digital.outbound'] flows=['abnormal.callee_no_answer'] signaling=['sig.digital.outbound', 'sig.release.callee_control'] routing=[]；
- `TC-PBXTRK-017`：paths=['trunk.fxs_digital.outbound'] flows=['abnormal.callee_no_answer'] signaling=['sig.digital.outbound', 'sig.release.mutual'] routing=[]；
- `TC-PBXTRK-018`：paths=['transit.sip_digital', 'transit.digital_sip'] flows=['abnormal.caller_cancel_ringing', 'abnormal.caller_abort_dialing', 'abnormal.callee_unallocated', 'abnormal.callee_no_answer'] signaling=['sig.digital.outbound', 'sig.transit.sip_to_digital', 'sig.transit.digital_to_sip'] routing=[]；汇接方向未明确，需人工确认 SIP→数字 或 数字→SIP
- `TC-PBXTRK-019`：paths=['trunk.fxs_digital.outbound'] flows=[] signaling=['sig.digital.outbound'] routing=['route.prefix.select']；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-020`：paths=['trunk.fxs_digital.outbound'] flows=[] signaling=['sig.digital.outbound'] routing=['route.prefix.select']；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-021`：paths=['trunk.fxs_digital.outbound'] flows=[] signaling=['sig.digital.outbound'] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-022`：paths=['trunk.fxs_digital.outbound'] flows=[] signaling=['sig.digital.outbound'] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-023`：paths=['transit.sip_digital', 'transit.digital_sip'] flows=[] signaling=['sig.digital.outbound', 'sig.transit.sip_to_digital', 'sig.transit.digital_to_sip'] routing=[]；汇接方向未明确，需人工确认 SIP→数字 或 数字→SIP；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXTRK-024`：paths=['trunk.fxs_digital.outbound'] flows=[] signaling=['sig.digital.outbound'] routing=[]；已识别呼叫路径，但未识别正常/异常流程
- `TC-PBXSUP-018`：paths=['local.fxs_fxs.same_board', 'local.fxs_fxs.cross_board'] flows=['abnormal.callee_no_answer'] signaling=[] routing=[]；FXS-FXS 未注明板内/板间，需人工确认或拆成两条
- `TC-PBXTRK-101`：paths=['trunk.digital_ip.inbound'] flows=['normal.caller_hangup', 'normal.callee_hangup'] signaling=['sig.digital.inbound'] routing=['route.prefix.select']；
