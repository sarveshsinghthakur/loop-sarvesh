import { lazy, Suspense } from 'react'
import { motion } from 'framer-motion'
import { Shield, Bot, Terminal, Cpu, Lock, Workflow, Sparkles, Download,
  GitBranch, ArrowRight, Check, Zap, Layers, Globe,
} from 'lucide-react'
const Scene3D = lazy(() => import('./components/Scene3D'))
import Logo from './components/Logo'

const fadeUp = {
  hidden: { opacity: 0, y: 30 },
  show: { opacity: 1, y: 0, transition: { duration: 0.6 } },
}

const features = [
  { icon: Bot, title: 'Autonomous Agents', desc: 'Plan, act, and use tools to finish real tasks end to end.' },
  { icon: Shield, title: 'Malware Scanner', desc: 'Layered scanning with ClamAV, YARA, Semgrep, Bandit and heuristics.' },
  { icon: Lock, title: 'Safe Remediation', desc: 'Quarantine and fix threats with review before any change.' },
  { icon: Workflow, title: 'Connectors & MCP', desc: 'Connect tools and services through the Model Context Protocol.' },
  { icon: Terminal, title: 'TUI + CLI', desc: 'A fast terminal UI and a scriptable command line for every task.' },
  { icon: Globe, title: 'Local Web GUI', desc: 'A clean browser interface served on your own machine.' },
  { icon: Cpu, title: 'Bring Your Own Key', desc: 'Add your provider key and run with the model you choose.' },
  { icon: Layers, title: 'Automation', desc: 'Schedule tasks and run workflows without manual steps.' },
]

const steps = [
  { n: '01', title: 'Install', cmd: 'pip install loop-sarvesh', desc: 'One command installs LOOP and the loop command.' },
  { n: '02', title: 'Open the GUI', cmd: 'loop --gui', desc: 'Starts the local web interface at 127.0.0.1:8765.' },
  { n: '03', title: 'Use the CLI', cmd: 'loop', desc: 'Chat, run tasks, and scan from your terminal.' },
  { n: '04', title: 'Add your key', cmd: 'Settings → Providers', desc: 'Paste your provider API key in the GUI or CLI.' },
]

export default function App() {
  return (
    <div className="min-h-screen bg-[#05060a] text-white overflow-x-hidden">
      {/* Nav */}
      <header className="fixed top-0 inset-x-0 z-50 glass">
        <div className="max-w-7xl mx-auto px-6 h-16 flex items-center justify-between">
          <a href="#" className="flex items-center gap-3">
            <Logo size={34} />
            <span className="font-semibold tracking-tight text-lg">LOOP</span>
            <span className="text-xs text-white/40 hidden sm:inline">Agentic AI</span>
          </a>
          <nav className="hidden md:flex items-center gap-8 text-sm text-white/70">
            <a href="#features" className="hover:text-white transition">Features</a>
            <a href="#install" className="hover:text-white transition">Install</a>
            <a href="#cli" className="hover:text-white transition">CLI</a>
            <a href="#providers" className="hover:text-white transition">Providers</a>
          </nav>
          <a
            href="https://pypi.org/project/loop-sarvesh/"
            target="_blank"
            rel="noreferrer"
            className="text-sm px-4 py-2 rounded-full bg-white text-black font-medium hover:bg-white/90 transition flex items-center gap-2"
          >
            <Download size={15} /> Install
          </a>
        </div>
      </header>

      {/* Hero */}
      <section className="relative h-screen min-h-[700px] flex items-center justify-center">
        <div className="absolute inset-0 grid-bg opacity-40" />
        <div className="absolute inset-0">
          <Suspense fallback={null}>
            <Scene3D />
          </Suspense>
        </div>
        <div className="relative z-10 text-center px-6 max-w-4xl pointer-events-none">
          <motion.div
            initial={{ opacity: 0, scale: 0.9 }}
            animate={{ opacity: 1, scale: 1 }}
            transition={{ duration: 0.8 }}
            className="inline-flex items-center gap-2 px-4 py-1.5 rounded-full glass text-xs text-white/70 mb-8"
          >
            <Sparkles size={13} /> Agentic AI that runs on your machine
          </motion.div>
          <motion.h1
            initial={{ opacity: 0, y: 40 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.9, delay: 0.1 }}
            className="text-5xl md:text-7xl font-bold tracking-tight leading-[1.05]"
          >
            LOOP
            <span className="block text-white/50 text-3xl md:text-5xl mt-3 font-medium">
              Autonomous AI Agent Platform
            </span>
          </motion.h1>
          <motion.p
            initial={{ opacity: 0, y: 30 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.9, delay: 0.25 }}
            className="mt-8 text-white/60 text-lg max-w-2xl mx-auto"
          >
            Agents, a layered malware scanner, safe remediation, connectors and a local GUI.
            Bring your own provider key and stay in control.
          </motion.p>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.9, delay: 0.4 }}
            className="mt-10 flex flex-col sm:flex-row items-center justify-center gap-4 pointer-events-auto"
          >
            <a
              href="#install"
              className="px-7 py-3.5 rounded-full bg-white text-black font-semibold hover:scale-105 transition flex items-center gap-2"
            >
              Get Started <ArrowRight size={17} />
            </a>
            <a
              href="#features"
              className="px-7 py-3.5 rounded-full glass text-white font-medium hover:bg-white/10 transition"
            >
              Explore Features
            </a>
          </motion.div>
        </div>
        <div className="absolute bottom-8 left-1/2 -translate-x-1/2 text-white/30 text-xs animate-bounce">
          Scroll to explore
        </div>
      </section>

      {/* Features */}
      <section id="features" className="relative py-28 px-6">
        <div className="max-w-7xl mx-auto">
          <motion.div
            variants={fadeUp}
            initial="hidden"
            whileInView="show"
            viewport={{ once: true }}
            className="text-center mb-16"
          >
            <span className="text-xs uppercase tracking-[0.3em] text-white/40">Capabilities</span>
            <h2 className="text-4xl md:text-5xl font-bold mt-4">Everything in one agent</h2>
            <p className="text-white/50 mt-4 max-w-xl mx-auto">
              LOOP combines an agent runtime with security tooling and a local interface.
            </p>
          </motion.div>
          <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-5">
            {features.map((f, i) => (
              <motion.div
                key={f.title}
                variants={fadeUp}
                initial="hidden"
                whileInView="show"
                viewport={{ once: true }}
                transition={{ delay: i * 0.06 }}
                whileHover={{ y: -6 }}
                className="glass rounded-2xl p-6 group"
              >
                <div className="w-11 h-11 rounded-xl bg-white/10 flex items-center justify-center mb-4 group-hover:bg-white group-hover:text-black transition">
                  <f.icon size={20} />
                </div>
                <h3 className="font-semibold text-lg">{f.title}</h3>
                <p className="text-sm text-white/50 mt-2 leading-relaxed">{f.desc}</p>
              </motion.div>
            ))}
          </div>
        </div>
      </section>

      {/* Install */}
      <section id="install" className="relative py-28 px-6 border-t border-white/5">
        <div className="max-w-6xl mx-auto">
          <motion.div
            variants={fadeUp}
            initial="hidden"
            whileInView="show"
            viewport={{ once: true }}
            className="text-center mb-16"
          >
            <span className="text-xs uppercase tracking-[0.3em] text-white/40">Quick Start</span>
            <h2 className="text-4xl md:text-5xl font-bold mt-4">Download and run in minutes</h2>
            <p className="text-white/50 mt-4">Requires Python 3.12 or newer.</p>
          </motion.div>
          <div className="grid md:grid-cols-2 gap-5">
            {steps.map((s, i) => (
              <motion.div
                key={s.n}
                variants={fadeUp}
                initial="hidden"
                whileInView="show"
                viewport={{ once: true }}
                transition={{ delay: i * 0.08 }}
                className="glass rounded-2xl p-6 flex gap-5"
              >
                <div className="text-3xl font-bold text-white/15">{s.n}</div>
                <div className="flex-1">
                  <h3 className="font-semibold text-lg">{s.title}</h3>
                  <code className="block mt-3 px-4 py-2.5 rounded-lg bg-black/60 border border-white/10 text-sm text-emerald-300 font-mono">
                    {s.cmd}
                  </code>
                  <p className="text-sm text-white/50 mt-3">{s.desc}</p>
                </div>
              </motion.div>
            ))}
          </div>
          <motion.div
            variants={fadeUp}
            initial="hidden"
            whileInView="show"
            viewport={{ once: true }}
            className="mt-8 glass rounded-2xl p-6 text-center"
          >
            <p className="text-white/60 text-sm">
              Or install from PyPI:{' '}
              <a
                href="https://pypi.org/project/loop-sarvesh/"
                target="_blank"
                rel="noreferrer"
                className="text-white underline underline-offset-4"
              >
                pypi.org/project/loop-sarvesh
              </a>
            </p>
          </motion.div>
        </div>
      </section>

      {/* CLI */}
      <section id="cli" className="relative py-28 px-6 border-t border-white/5">
        <div className="max-w-6xl mx-auto grid lg:grid-cols-2 gap-12 items-center">
          <motion.div
            variants={fadeUp}
            initial="hidden"
            whileInView="show"
            viewport={{ once: true }}
          >
            <span className="text-xs uppercase tracking-[0.3em] text-white/40">Terminal</span>
            <h2 className="text-4xl md:text-5xl font-bold mt-4">A CLI and TUI built for speed</h2>
            <p className="text-white/50 mt-5 leading-relaxed">
              Run <code className="text-white">loop</code> to open the terminal interface.
              Chat with your agent, run tasks, scan files, and manage providers without leaving the shell.
            </p>
            <ul className="mt-6 space-y-3 text-sm text-white/70">
              {['Interactive chat and task runner', 'Model picker and provider setup', 'Scanner and quarantine commands', 'Works on Windows, macOS and Linux'].map((t) => (
                <li key={t} className="flex items-center gap-3">
                  <Check size={16} className="text-emerald-400" /> {t}
                </li>
              ))}
            </ul>
          </motion.div>
          <motion.div
            variants={fadeUp}
            initial="hidden"
            whileInView="show"
            viewport={{ once: true }}
            className="rounded-2xl overflow-hidden border border-white/10 bg-black/80 shadow-2xl"
          >
            <div className="flex items-center gap-2 px-4 py-3 border-b border-white/10 bg-white/5">
              <span className="w-3 h-3 rounded-full bg-white/20" />
              <span className="w-3 h-3 rounded-full bg-white/20" />
              <span className="w-3 h-3 rounded-full bg-white/20" />
              <span className="ml-3 text-xs text-white/40 font-mono">loop</span>
            </div>
            <pre className="p-5 text-sm font-mono leading-relaxed text-white/80 overflow-x-auto">
{`$ pip install loop-sarvesh
$ loop --gui
  LOOP server starting
  GUI/API: http://127.0.0.1:8765

$ loop
  ∞✦ LOOP  ·  Agentic AI
  > scan ./downloads
  > summarize report.md
  > run "check open ports"`}
            </pre>
          </motion.div>
        </div>
      </section>

      {/* Providers */}
      <section id="providers" className="relative py-28 px-6 border-t border-white/5">
        <div className="max-w-5xl mx-auto text-center">
          <motion.div
            variants={fadeUp}
            initial="hidden"
            whileInView="show"
            viewport={{ once: true }}
          >
            <span className="text-xs uppercase tracking-[0.3em] text-white/40">Bring Your Own Key</span>
            <h2 className="text-4xl md:text-5xl font-bold mt-4">Use your own provider</h2>
            <p className="text-white/50 mt-5 max-w-2xl mx-auto">
              LOOP works with OpenAI-compatible providers. Add your API key in the GUI under
              Settings → Providers, or from the CLI. Keys are stored locally on your machine.
            </p>
            <div className="mt-10 grid sm:grid-cols-3 gap-5 text-left">
              {[
                { icon: Zap, title: 'Fast setup', desc: 'Paste a key and pick a model. No config files needed.' },
                { icon: Lock, title: 'Local storage', desc: 'Your keys stay on your machine, not on a server.' },
                { icon: Shield, title: 'You stay in control', desc: 'Choose the model and limits for every task.' },
              ].map((c) => (
                <div key={c.title} className="glass rounded-2xl p-6">
                  <c.icon size={22} className="text-white/80" />
                  <h3 className="font-semibold mt-4">{c.title}</h3>
                  <p className="text-sm text-white/50 mt-2">{c.desc}</p>
                </div>
              ))}
            </div>
          </motion.div>
        </div>
      </section>

      {/* CTA */}
      <section className="relative py-28 px-6 border-t border-white/5">
        <motion.div
          variants={fadeUp}
          initial="hidden"
          whileInView="show"
          viewport={{ once: true }}
          className="max-w-4xl mx-auto text-center glass rounded-3xl p-14 relative overflow-hidden"
        >
          <div className="absolute -top-24 -right-24 w-72 h-72 rounded-full bg-white/5 blur-3xl" />
          <Logo size={64} />
          <h2 className="text-4xl md:text-5xl font-bold mt-6">Start your first loop today</h2>
          <p className="text-white/50 mt-4">Install LOOP and run your first agent in under a minute.</p>
          <div className="mt-8 flex flex-col sm:flex-row items-center justify-center gap-4">
            <a
              href="https://pypi.org/project/loop-sarvesh/"
              target="_blank"
              rel="noreferrer"
              className="px-7 py-3.5 rounded-full bg-white text-black font-semibold hover:scale-105 transition flex items-center gap-2"
            >
              <Download size={17} /> pip install loop-sarvesh
            </a>
            <a
              href="https://github.com"
              target="_blank"
              rel="noreferrer"
              className="px-7 py-3.5 rounded-full glass font-medium hover:bg-white/10 transition flex items-center gap-2"
            >
              <GitBranch size={17} /> View Source
            </a>
          </div>
        </motion.div>
      </section>

      {/* Footer */}
      <footer className="border-t border-white/5 py-10 px-6">
        <div className="max-w-7xl mx-auto flex flex-col md:flex-row items-center justify-between gap-4 text-sm text-white/40">
          <div className="flex items-center gap-3">
            <Logo size={24} />
            <span>LOOP — Agentic AI</span>
          </div>
          <div className="flex items-center gap-6">
            <a href="#features" className="hover:text-white transition">Features</a>
            <a href="#install" className="hover:text-white transition">Install</a>
            <a href="https://pypi.org/project/loop-sarvesh/" target="_blank" rel="noreferrer" className="hover:text-white transition">PyPI</a>
          </div>
        </div>
      </footer>
    </div>
  )
}