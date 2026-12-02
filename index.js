/**
 * dsh-deltaforce-cut —— 把「三角洲击杀高光剪辑」的完整作业规程注册成一个 skill。
 *
 * 只在 ctx.skills 上注册一条内存 skill，不写文件、不发网络请求、不碰用户状态。
 */
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'dsh-deltaforce-cut'
export const inject = ['skills']

const HERE = dirname(fileURLToPath(import.meta.url))

/** 去掉 YAML frontmatter，只留正文；frontmatter 里的元数据由下面的常量提供。 */
function readBody(file) {
  const raw = readFileSync(join(HERE, file), 'utf8').replace(/^\uFEFF/, '')
  const m = raw.match(/^---\r?\n[\s\S]*?\r?\n---\r?\n([\s\S]*)$/)
  return (m ? m[1] : raw).trim()
}

export const SKILL = {
  name: 'dsh-deltaforce-cut',
  description:
    'Use when cutting 《三角洲行动》 Delta Force recordings into kill highlights (「剪出击杀操作」), '
    + 'judging which kill banner is a real kill versus an assist or an AI soldier, finding the shot '
    + 'that caused the kill, or producing a finished MP4, cover and editable JianyingPro (剪映) draft '
    + 'with motion titles, transitions, an original score and timed sound effects.',
  whenToUse:
    'User hands over Delta Force DVR clips (e.g. NVIDIA instant-replay files) and asks to cut the kills, '
    + 'or asks to finish, review or revise a release cut and its matching multi-track 剪映 draft.',
  // 注意：正文在 apply() 里读，不要放在模块作用域——
  // 模块会被 ESM 缓存，放这里会导致改了 SKILL.md 但重载后仍是旧正文。
  // 加载器校验要求 source 必须是字符串（register 只校验 name/description）
  source: 'plugin:dsh-deltaforce-cut',
  // 把包目录暴露给模型：技能里的 scripts/xxx.py 都是相对这里的
  resourceBase: { kind: 'directory', path: HERE },
}

export function apply(ctx) {
  ctx.effect(() => ctx.skills.register({ ...SKILL, content: readBody('SKILL.md') }))
}
