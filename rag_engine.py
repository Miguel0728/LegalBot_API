import os, re, logging, numpy as np
from sentence_transformers import SentenceTransformer
from openai import OpenAI
from dotenv import load_dotenv
from sklearn.metrics.pairwise import cosine_similarity
from prompt import get_functional_prompt, ROUTER_SYSTEM_PROMPT
from cache import RAGCache

load_dotenv()
logger = logging.getLogger(__name__)

# Configuración centralizada de Agentes y sus Tomos
AGENT_CONFIG = {
    "CALCULADOR": None, # Acceso Universal
    "GESTOR": None,     # Acceso Universal
    "ESTRATEGA": None,  # Acceso Universal
    "LEXICOGRAFO": None,# Acceso Universal
    "BIBLIOTECARIO": None, # Acceso Universal para que pueda consultar índices de Reg 13 y otros.
    "GENERAL": None
}

class RAGEngine:
    _instance = None
    def __new__(cls):
        if not cls._instance:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        self.client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        self.deployment_name = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.embedding_model = SentenceTransformer(os.getenv('LOCAL_EMBEDDING_MODEL', 'all-MiniLM-L6-v2'))
        self.cache, self.res_cache = RAGCache(), None
        
        data = self.cache.load()
        if data:
            self.chunks, self.embeddings = data
            # Check dimension mismatch
            model_dim = self.embedding_model.get_sentence_embedding_dimension()
            if self.embeddings is not None and self.embeddings.shape[1] != model_dim:
                logger.warning(f"⚠️ Dimension mismatch: Cache has {self.embeddings.shape[1]}, Model has {model_dim}. Regenerating...")
                self.chunks = self._load()
                self.embeddings = self.embedding_model.encode([c["content"] for c in self.chunks]) if self.chunks else None
                if self.chunks: self.cache.save(self.chunks, self.embeddings)
            else:
                logger.info(f"✅ RAG: {len(self.chunks)} chunks cacheados")
        else:
            self.chunks = self._load()
            self.embeddings = self.embedding_model.encode([c["content"] for c in self.chunks]) if self.chunks else None
            if self.chunks: self.cache.save(self.chunks, self.embeddings)

        if self.chunks: self._build_indices()

    def _build_indices(self):
        self.d_idx = {}
        for c in self.chunks:
            if c.get('type') and c.get('key_id'):
                key = (c['type'], c['key_id'])
                self.d_idx.setdefault(key, []).append(c)
            c['_n_txt'] = self._norm(c['content'])
            c['_n_ref'] = self._norm(c.get('ref', ''))

    def _norm(self, t):
        for a, b in [("á","a"),("é","e"),("í","i"),("ó","o"),("ú","u")]: t = t.replace(a,b).replace(a.upper(),b.upper())
        return t.lower()

    def _load(self):
        import glob
        chunks, patterns = [], [
            (r'^TOMO[\s_]+([IVXLCDM]+|[0-9]+)', "tomo", "TOMO"), 
            (r'^T[OÓ]PICO\s+(\d+(?:\.\d+)?)', "top", "TOPICO"),
            (r'^CAP[IÍ]TULO[\s_:.]+(\d+(?:\.\d+)?)', "cap", "CAPITULO"),
            (r'^REGLA\s+(\d+\.\d+\.\d+)(?!\.)', "reg", "REGLA"),
            (r'^SECCI[OÓ]N\s+(\d+(\.\d+)*)', "sec", "SECCION"),
            (r'^\s*TABLA\s*(\d+\.[\d\.]+)', "tab", "TABLA"), 
            (r'^(\d+\.\d+\.\d+\.\d+)', "sec", "SECCION"), (r'^(\d+\.\d+\.\d+)(?!\.)', "reg", "REGLA"),
            (r'^(\d+\.\d+)(?!\.)', "cap", "CAPITULO"), (r'^ENMIENDA\s+([IVXLCDM]+|[0-9]+)', "enmienda", "ENMIENDA")
        ]
        regexes = [(re.compile(p, re.I), k, t) for p, k, t in patterns]

        for path in glob.glob('data/*.txt'):
            fname = os.path.basename(path).lower()
            if 'constitucion' in fname or 'entrenamiento' in fname: lbl = 'CONSTITUCION'
            elif 'reglamento-num-13' in fname: lbl = 'REGLAMENTO13'
            elif 'reglamento43' in fname: lbl = 'REGLAMENTO43'
            elif (m := re.search(r'tomo(\d+)', fname)): lbl = m.group(1)
            else: lbl = fname.replace('.txt','').upper()
            with open(path, 'r', encoding='utf-8') as f: content = f.read()
            
            curr, meta = [], {"tomo": lbl, "ref": lbl}
            for line in filter(None, [l.strip() for l in content.split('\n')]):
                matched = False
                for pat, key, type_str in regexes:
                    m = pat.match(line)
                    if m:
                        # Logic Toc: Append if small & same tomo
                        if lbl == "TABLADECONTENIDO" and len(curr) < 1000 and type_str != "TOMO": break
                        if curr: chunks.append(self._mk_chunk(curr, meta))
                        
                        doc_prefix = f"Tomo {lbl}" if lbl.isdigit() else lbl.replace("REGLAMENTO", "Reglamento ")
                        if doc_prefix == "CONSTITUCION": doc_prefix = "Constitución"
                        
                        meta, curr, matched = {"tomo": lbl, "ref": f"{doc_prefix} - {line}", "type": type_str.lower(), "key_id": m.group(1)}, [line], True
                        break
                if not matched:
                    if lbl == "12" and (m := re.match(r'^(\d+\.\s+)?([^—~:-]{2,60})\s*[—~:-]', line)):
                        if curr: chunks.append(self._mk_chunk(curr, meta))
                        meta, curr = {"tomo": "12", "ref": f"TOMO 12 - {m.group(2).strip().upper()}", "type": "definicion"}, [line]
                    else: curr.append(line)
            if curr: chunks.append(self._mk_chunk(curr, meta))
        return [c for c in chunks if c]

    def _mk_chunk(self, lines, meta):
        txt = '\n'.join(lines).strip()
        return {**meta, "content": txt} if len(txt) >= 30 or meta.get('type') in ['tabla','definicion','tomo','enmienda'] else None

    def _score(self, q_norm, ch, base_score):
        sc = base_score
        c_txt, c_ref = ch['_n_txt'], ch['_n_ref']
        if 'tomo' in q_norm and ch.get('type') == 'tomo': sc *= 3.0
        if ch.get('tomo') == 'CONSTITUCION': sc *= 1.5
        if 'enmienda' in q_norm and 'enmienda' in ch.get('type',''): sc *= 2.0
        
        q_ws = [w for w in q_norm.split() if len(w)>2 or w in ('i','ii','iii','iv','v')] # Simplified keywords
        if (hits := sum(1 for w in q_ws if w in c_txt)): sc += 0.05 * hits
        if (hits := sum(1 for w in q_ws if w in c_ref)): sc += 0.3 * hits
        return sc

    def retrieve(self, query, top_k=10, allowed=None):
        if not self.chunks or self.embeddings is None: return []
        res, seen = [], set()

        # 1. Direct Hit
        if (m := re.search(r'(TABLA|REGLA|SECCI[OÓ]N|CAP[IÍ]TULO|T[OÓ]PICO)?\s*(\d+(\.\d+)*)', query, re.I)):
            p, k = (m.group(1).lower() if m.group(1) else ""), m.group(2)
            t = None
            if "tab" in p: t = "tabla"
            elif "top" in p: t = "topico" # Support for Topico
            else:
                pt = len(k.split('.'))
                t = "capitulo" if pt==2 else ("regla" if pt==3 else ("seccion" if pt>=4 else None))
            
            if t: res.extend([c for c in self.d_idx.get((t, k), []) if c['content'] not in seen and seen.add(c['content']) is None])

        # 2. Semantic
        q_emb = self.embedding_model.encode([query])
        sims = cosine_similarity(q_emb, self.embeddings)[0]
        # Top 100 fast sort
        idxs = np.argpartition(sims, -100)[-100:] if len(sims) > 100 else range(len(sims))
        
        q_n = self._norm(query)
        ranked = sorted([(self._score(q_n, self.chunks[i], sims[i]), self.chunks[i]) 
                         for i in idxs if sims[i] >= 0.1 and (allowed is None or str(self.chunks[i].get('tomo')) in allowed)], 
                        key=lambda x: x[0], reverse=True)
        
        for _, ch in ranked:
            if len(res) >= top_k: break
            if ch['content'] not in seen:
                # Inject score for sorting later (critical fix)
                ch['_score'] = _ 
                res.append(ch); seen.add(ch['content'])
        return res

    def get_response(self, msg, history=None, filtro_usuario=None):
        try:
            # Router
            try:
                r = self.client.chat.completions.create(model=self.deployment_name, messages=[{"role":"system","content":ROUTER_SYSTEM_PROMPT},{"role":"user","content":msg}], temperature=0, max_tokens=10)
                agent = r.choices[0].message.content.strip().upper()
                agent = agent if agent in AGENT_CONFIG else "GENERAL"
            except: agent = "GENERAL"

            # ReAct Loop Integrado al Router
            import json
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "buscar_base_legal",
                        "description": "Busca en las bases de datos legales de la Junta de Planificación. Especifica en qué reglamento buscar y el término.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "reglamento": {
                                    "type": "string",
                                    "enum": ["CONSTITUCION", "REGLAMENTO_CONJUNTO", "REGLAMENTO_13", "TODOS"],
                                    "description": "El reglamento en el cual buscar. CONSTITUCION: Enmiendas y Artículos de la Constitución de EE.UU. (AUTORIDAD SUPREMA — busca aquí primero ante cualquier conflicto legal). CONJUNTO: permisos/zonificación de PR en general. 13: inundaciones. TODOS: busca en todos los documentos."
                                },
                                "query": {
                                    "type": "string",
                                    "description": "Término semántico de búsqueda breve y directo (ej. 'exacción por impacto', 'junta de comunidad', 'zona inundable')."
                                }
                            },
                            "required": ["reglamento", "query"]
                        }
                    }
                }
            ]

            sliced_history = (history or [])[-8:]
            
            # Instrucciones extra inyectadas al prompt base del agente seleccionado
            system_prompt = get_functional_prompt(agent) + "\n\nINSTRUCCIONES OBLIGATORIAS: Eres un Agente Autónomo. DEBES usar la herramienta `buscar_base_legal` para buscar y leer las regulaciones antes de responder. Puedes invocarla varias veces seguidas si los resultados iniciales no contienen tu respuesta. No inventes artículos. Basa tus argumentos sólo en lo devuelto por la herramienta."
            
            messages = [{"role": "system", "content": system_prompt}] + sliced_history + [{"role": "user", "content": msg}]
            
            MAX_ITER = 3
            iter_count = 0
            refs = []
            
            logger.info(f"🤖 LegalBot [{agent}] iniciando ReAct...")
            
            while iter_count < MAX_ITER:
                iter_count += 1
                response = self.client.chat.completions.create(
                    model=self.deployment_name,
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    temperature=0.1
                )
                
                resp_msg = response.choices[0].message
                
                if not resp_msg.tool_calls:
                    final_resp = resp_msg.content.strip() if resp_msg.content else "Proceso completado temporalmente."
                    final_resp = re.sub(r'^Agente \w+:[^\n]*\n?', '', final_resp).strip()
                    return {"respuesta": final_resp, "referencias": list(set(refs)), "agent_used": agent}
                    
                messages.append(resp_msg)
                
                for tc in resp_msg.tool_calls:
                    if tc.function.name == "buscar_base_legal":
                        args = json.loads(tc.function.arguments)
                        reg_choice = args.get("reglamento", "TODOS")
                        query = args.get("query", msg)
                        
                        logger.info(f"🛠️  MultiTool -> Busca en {reg_choice}: '{query}'")
                        
                        allowed_tomos = None
                        if reg_choice == "CONSTITUCION":
                            allowed_tomos = ["CONSTITUCION"]
                        elif reg_choice == "REGLAMENTO_13":
                            allowed_tomos = ["REGLAMENTO13"]
                        elif reg_choice == "REGLAMENTO_CONJUNTO":
                            allowed_tomos = [str(i) for i in range(1, 13)]
                        elif reg_choice == "REGLAMENTO_43":
                            allowed_tomos = ["REGLAMENTO43"]

                        # Override del usuario: si seleccionó un reglamento específico, tiene prioridad
                        _FILTRO_MAP = {
                            'conjunto':     [str(i) for i in range(1, 13)],
                            'reglamento13': ['REGLAMENTO13'],
                            'reglamento43': ['REGLAMENTO43'],
                            'constitucion': ['CONSTITUCION'],
                        }
                        if filtro_usuario and filtro_usuario in _FILTRO_MAP:
                            allowed_tomos = _FILTRO_MAP[filtro_usuario]
                            logger.info(f"🔍 Filtro usuario activo: {filtro_usuario} → {allowed_tomos}")

                        # Si el Bibliotecario u otro Agente tiene override duro de cuáles ver
                        if AGENT_CONFIG.get(agent):
                            if allowed_tomos:
                                allowed_tomos = list(set(allowed_tomos).intersection(set(AGENT_CONFIG[agent])))
                            else:
                                allowed_tomos = AGENT_CONFIG[agent]
                                
                        # Pesca directa a los tomos permitidos
                        res = self.retrieve(query, top_k=15, allowed=allowed_tomos)
                        
                        if not res:
                            ctx_text = "La base de datos devolvió 0 hallazgos para en este documento. Por favor, cambia tu query por sinónimos o busca en otro reglamento."
                        else:
                            ctx_text = "RESULTADOS ENCONTRADOS:\n\n"
                            for r in res[:8]: # Sólo los mejores 8 evitan estallar el token limit rápido
                                ctx_text += f"[{r['ref']}]\n{r['content']}\n\n---\n\n"
                                refs.append(r['ref'])
                                
                        messages.append({
                            "tool_call_id": tc.id,
                            "role": "tool",
                            "name": tc.function.name,
                            "content": ctx_text
                        })
                        
            logger.warning("⏱️ Límite de iteraciones alcanzado. Resumiendo hallazgos...")
            final = self.client.chat.completions.create(model=self.deployment_name, messages=messages, temperature=0.1)
            resp = final.choices[0].message.content.strip()
            
            resp = re.sub(r'^Agente \w+:[^\n]*\n?', '', resp).strip()
            
            return {"respuesta": resp, "referencias": list(set(refs)), "agent_used": agent}
        except Exception as e: return {"error": str(e)}

rag_engine = RAGEngine()
