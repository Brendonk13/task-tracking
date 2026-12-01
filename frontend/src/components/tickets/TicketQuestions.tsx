import { useRef, useState } from "react"
import { ChevronRight, X } from "lucide-react"
import {
  useAddQuestion,
  useRemoveQuestion,
  type Question,
  type QuestionAnswer,
  type TicketDetail,
} from "@/api/hooks/tickets"
import { CheckMeta, CheckRunControls } from "@/components/tickets/TicketCheckRun"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"

/**
 * One answer, with when the session was asked, which session it was and the commit it read.
 * An answer is about the code at that commit, so the commit is what tells a reader whether it
 * may have gone stale. One session answers every question of a run, so its resume command is
 * left to the run's line at the top of the section rather than repeated on each answer.
 */
function AnswerBody({
  answer,
  shownSessions,
}: {
  answer: QuestionAnswer
  shownSessions: ReadonlySet<string>
}) {
  return (
    <>
      <p className="text-sm text-foreground/90 whitespace-pre-wrap">{answer.answer}</p>
      <CheckMeta
        label="Asked"
        at={answer.asked_at}
        commitSha={answer.commit_sha}
        session={answer.session}
        showResume={answer.session === null || !shownSessions.has(answer.session.session_id)}
      />
    </>
  )
}

function QuestionRow({
  ticketId,
  question,
  shownSessions,
}: {
  ticketId: number
  question: Question
  shownSessions: ReadonlySet<string>
}) {
  const remove = useRemoveQuestion(ticketId)
  // Newest first: the first answer is the current one, the rest are earlier askings.
  const [latest, ...earlier] = question.answers

  return (
    <li data-answered={latest !== undefined} className="flex flex-col gap-1 py-2">
      <div className="flex items-start gap-2">
        <p className="min-w-0 flex-1 text-sm font-medium whitespace-pre-wrap">{question.text}</p>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={`Remove question: ${question.text}`}
          disabled={remove.isPending}
          onClick={() => remove.mutate(question.id)}
        >
          <X aria-hidden="true" />
        </Button>
      </div>
      {latest === undefined ? (
        <p className="text-sm text-muted-foreground">Not asked yet.</p>
      ) : (
        // Closed by default: the questions are what a reader scans, an answer is opened on demand.
        <details className="group text-sm">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1 text-xs text-muted-foreground [&::-webkit-details-marker]:hidden">
            <ChevronRight
              aria-hidden="true"
              className="size-3.5 transition-transform group-open:rotate-90"
            />
            Answer
            {earlier.length > 0 && ` · ${earlier.length} earlier`}
          </summary>
          <div className="mt-1 flex flex-col gap-1 pl-4.5">
            <AnswerBody answer={latest} shownSessions={shownSessions} />
            {earlier.length > 0 && (
              <details className="text-sm">
                <summary className="cursor-pointer text-xs text-muted-foreground">
                  {earlier.length} earlier {earlier.length === 1 ? "answer" : "answers"}
                </summary>
                <ol
                  aria-label={`Earlier answers to ${question.text}`}
                  className="mt-1 flex flex-col gap-2 border-l pl-3"
                >
                  {earlier.map((answer) => (
                    <li key={answer.id} className="flex flex-col gap-1">
                      <AnswerBody answer={answer} shownSessions={shownSessions} />
                    </li>
                  ))}
                </ol>
              </details>
            )}
          </div>
        </details>
      )}
      {remove.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not remove question.
        </p>
      )}
    </li>
  )
}

function AddQuestionForm({ ticketId }: { ticketId: number }) {
  const [text, setText] = useState("")
  const textRef = useRef<HTMLInputElement>(null)
  const addQuestion = useAddQuestion(ticketId)
  const canSubmit = text.trim() !== "" && !addQuestion.isPending

  return (
    <form
      className="flex flex-wrap items-end gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        if (!canSubmit) return
        addQuestion.mutate(text.trim(), {
          onSuccess: () => {
            setText("")
            textRef.current?.focus()
          },
        })
      }}
    >
      <div className="flex min-w-56 flex-1 flex-col gap-1">
        <Label htmlFor="question-text">New question</Label>
        <Input
          ref={textRef}
          id="question-text"
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="Which endpoint writes the timeline entry?"
          className="h-8"
        />
      </div>
      <Button type="submit" size="sm" disabled={!canSubmit}>
        Add question
      </Button>
      {addQuestion.isError && (
        <p role="alert" className="basis-full text-sm text-destructive">
          Could not add question.
        </p>
      )}
    </form>
  )
}

/** What somebody wants to know about this ticket, and what a session said when it was asked. */
export function TicketQuestions({ ticket }: { ticket: TicketDetail }) {
  const empty = ticket.questions.length === 0
  // The sessions whose resume commands the run controls already show, beside the button.
  const shownSessions = new Set(
    (ticket.check_runs.questions?.sessions ?? [])
      .filter((session) => session.directory !== null)
      .map((session) => session.session_id),
  )

  return (
    <section aria-labelledby="questions-heading" className="flex flex-col gap-2">
      <h2 id="questions-heading" className="text-lg font-medium">
        Questions
      </h2>
      <CheckRunControls ticket={ticket} check="questions" label="Ask questions" empty={empty} />
      {empty ? (
        <p className="text-sm text-muted-foreground">No questions yet.</p>
      ) : (
        <ul aria-label="Questions" className="flex flex-col divide-y">
          {ticket.questions.map((question) => (
            <QuestionRow
              key={question.id}
              ticketId={ticket.id}
              question={question}
              shownSessions={shownSessions}
            />
          ))}
        </ul>
      )}
      <AddQuestionForm ticketId={ticket.id} />
    </section>
  )
}
