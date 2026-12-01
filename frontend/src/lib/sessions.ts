/**
 * The shell command that reopens a Claude Code session where it ran. Kept in one place so a
 * command shown on a page and the one a resume button copies cannot drift apart.
 */
export function resumeCommand(directory: string, sessionId: string): string {
  return `cd ${directory} && claude --resume ${sessionId}`
}
