import Link from "next/link";
import { Board, Closed, localTime } from "@/lib/console";
import { CardList, moreStyle, Ticket } from "./Tickets";

const day = (at: string) => localTime(at).slice(0, 5);

export function ClosedTickets({ board, base, path }: { board: Board; base: string; path?: string }) {
  if (!board.closed) return <p>讀不到結案的票</p>;
  const today = day(board.read_at);
  const finished: Closed[] = [];
  const groups = new Map([[today, finished]]);
  for (const card of board.closed) {
    const date = day(card.closed_at);
    if (!groups.has(date)) groups.set(date, []);
    groups.get(date)!.push(card);
  }
  const empty = <p className="text-muted">今天還沒有結案的票</p>;
  if (path) return <>
    {finished.length ? <p>今天結案 <b>{finished.length}</b> 張</p> : empty}
    {finished.slice(0, 2).map(card => <Ticket key={card.number} card={card} base={base} />)}
    <Link href={path} className={moreStyle}>
      {finished.length > 2 ? `今天還有 ${finished.length - 2} 張` : "看這週結案的"}
    </Link>
  </>;
  return <>{Array.from(groups, ([date, cards]) => (
    <section key={date} className="grid min-w-0 gap-2">
      <h3 className="mt-2 flex justify-between border-b border-border pb-1 text-muted">
        <b>{date === today ? "今天" : date}</b><span>{cards.length} 張</span>
      </h3>
      {cards.length ? <CardList cards={cards} base={base} /> : empty}
    </section>
  ))}</>;
}
