import Link from "next/link";
import type { ReactNode } from "react";

type Section = [id: string, heading: string, body: ReactNode];

export default function PolicyPage({ title, intro, sections }: {
  title: string;
  intro: string;
  sections: Section[];
}) {
  return (
    <div className="min-h-screen bg-[#fffaf1] text-[#172238]">
      <header className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-4 px-6 py-7">
        <Link href="/" className="text-xl font-bold tracking-tight">Callwise AI</Link>
        <nav aria-label="Policies" className="flex gap-5 text-sm">
          <Link className="hover:underline" href="/privacy">Privacy Policy</Link>
          <Link className="hover:underline" href="/terms">Terms of Service</Link>
        </nav>
      </header>
      <main className="mx-auto max-w-5xl px-6 pb-20">
        <div className="border-y border-stone-200 py-10 sm:py-14">
          <p className="text-sm font-medium text-teal-800">Effective 25 December 2026</p>
          <h1 className="mt-4 text-4xl font-bold tracking-tight sm:text-6xl">{title}</h1>
          <p className="mt-5 max-w-2xl text-lg leading-8">{intro}</p>
        </div>
        <div className="mt-10 grid gap-10 md:grid-cols-[13rem_1fr]">
          <nav aria-label="On this page" className="flex flex-col items-start gap-3 text-sm text-teal-900">
            {sections.map(([id, heading]) => <a key={id} href={"#" + id} className="hover:underline">{heading}</a>)}
          </nav>
          <article className="min-w-0 space-y-9 leading-7 text-slate-700 [&_a]:text-teal-800 [&_a]:underline [&_p+p]:mt-3">
            {sections.map(([id, heading, body]) => (
              <section id={id} key={id} className="scroll-mt-6">
                <h2 className="mb-3 text-xl font-bold text-slate-900">{heading}</h2>
                {body}
              </section>
            ))}
            <p className="border-t border-stone-200 pt-6">Contact Callwise AI at <a href="mailto:support@callwise.in">support@callwise.in</a>.</p>
          </article>
        </div>
      </main>
    </div>
  );
}
