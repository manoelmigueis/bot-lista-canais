"""Bot de lista de divulgação + catálogo de canais e grupos do Telegram, todo por botões.

Para quem usa: categorias, populares, recentes, busca, "meus canais" e modo inline.
Para o dono (ADMIN_ID): painel com publicar agora, horários, dias, colunas, links avulsos,
fixar, proteger, mídia, moderação, bloqueio, verificação, anúncio e exportação de usuários.
"""

import asyncio
import csv
import html
import io
import json
import logging
import os
import random
import re
import unicodedata
import sqlite3
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path

from telegram import (
    InlineKeyboardButton,
    KeyboardButton,
    ReplyKeyboardMarkup,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    MessageEntity,
    InlineQueryResultsButton,
    InputTextMessageContent,
    LinkPreviewOptions,
    MenuButtonWebApp,
    Message,
    Update,
    WebAppInfo,
)
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

PASTA = Path(__file__).parent
TZ = timezone(timedelta(hours=-4))  # Manaus, sem horário de verão
POR_PAGINA = 8
MAX_LINKS = 8  # links avulsos na lista

CATS_PADRAO = [  # (português, inglês, espanhol); depois o dono cria e exclui no painel
    ("📰 Notícias", "📰 News", "📰 Noticias"), ("😂 Humor", "😂 Humor", "😂 Humor"),
    ("🎬 Filmes e Séries", "🎬 Movies & Series", "🎬 Películas y Series"),
    ("🎵 Música", "🎵 Music", "🎵 Música"), ("⚽ Esportes", "⚽ Sports", "⚽ Deportes"),
    ("📚 Educação", "📚 Education", "📚 Educación"), ("💼 Negócios", "💼 Business", "💼 Negocios"),
    ("💻 Tecnologia", "💻 Technology", "💻 Tecnología"), ("🛍️ Ofertas", "🛍️ Deals", "🛍️ Ofertas"),
    ("🏠 Imóveis", "🏠 Real Estate", "🏠 Inmuebles"), ("🎮 Games", "🎮 Games", "🎮 Juegos"),
    ("📦 Outros", "📦 Others", "📦 Otros"),
]
DIAS = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"]  # convenção do PTB: 0 = domingo
DIAS_L = {"pt": DIAS, "en": ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
          "es": ["Dom", "Lun", "Mar", "Mié", "Jue", "Vie", "Sáb"]}
IDIOMAS = {"pt": "🇧🇷 Português", "en": "🇺🇸 English", "es": "🇪🇸 Español"}
ACEITA = {"canais": "só canais", "grupos": "só grupos", "ambos": "canais e grupos"}
# temas de cores: (nome, cores dos botões largos em sequência, cor dos botões lado a lado, como fica)
_A, _V, _R = "primary", "success", "danger"
CORES_TEMAS = {
    "elegante": ("🎨 Elegante", (_A, _R), _V, "largos azul e vermelho se revezando, pares verdes"),
    "calmo": ("🌊 Calmo", (_A,), _V, "largos azuis, pares verdes"),
    "sobrio": ("🩶 Sóbrio", (_A,), None, "largos azuis, pares sem cor"),
    "natural": ("🌿 Natural", (_V,), None, "largos verdes, pares sem cor"),
    "azul": ("🔵 Só azul", (_A,), _A, "tudo azul"),
    "verde": ("🟢 Só verde", (_V,), _V, "tudo verde"),
}
TEMAS = {k: (v[1], v[2]) for k, v in CORES_TEMAS.items()}
TEMAS_SORTEIO = ["elegante", "calmo", "sobrio", "natural"]
CORES = {**{k: v[0] for k, v in CORES_TEMAS.items()}, "nenhuma": "⚪ Sem cor", "sorteio": "🎲 Sorteio"}
CORES_ANTIGAS = {"xadrez": "elegante", "faixas": "elegante", "vermelho": "elegante"}
ORDEM = {"rodizio": "🔄 Rodízio", "membros": "👥 Por membros", "aleatoria": "🎲 Aleatória"}


def carregar_env() -> None:
    arq = PASTA / ".env"
    if not arq.exists():
        return
    for linha in arq.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if linha and not linha.startswith("#") and "=" in linha:
            k, v = linha.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


carregar_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0") or 0)
API_ID = int(os.environ.get("TG_API_ID", "0") or 0)    # busca global (opcional)
API_HASH = os.environ.get("TG_API_HASH", "")
SESSAO_BUSCA = PASTA / "busca"                         # criada pelo login_busca.py
# Versão web da lista (site + Mini App). O bot grava docs/canais.json; o GitHub Pages serve.
WEB_URL = os.environ.get("WEB_URL", "https://manoelmigueis.github.io/bot-lista-canais/")
ARQ_SITE = PASTA / "docs" / "canais.json"

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("lista")

# ================================================================ banco

db = sqlite3.connect(PASTA / "lista.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript(
    """
    CREATE TABLE IF NOT EXISTS config (chave TEXT PRIMARY KEY, valor TEXT);
    CREATE TABLE IF NOT EXISTS canais (
        chat_id INTEGER PRIMARY KEY, titulo TEXT, link TEXT, membros INTEGER,
        dono_id INTEGER, ativo INTEGER DEFAULT 1, ultimo_envio TEXT);
    CREATE TABLE IF NOT EXISTS envios (chat_id INTEGER, message_id INTEGER, apagar_em TEXT);
    CREATE TABLE IF NOT EXISTS usuarios (user_id INTEGER PRIMARY KEY, nome TEXT, username TEXT, criado_em TEXT);
    CREATE TABLE IF NOT EXISTS links (id INTEGER PRIMARY KEY AUTOINCREMENT, texto TEXT, url TEXT,
        posicao TEXT DEFAULT 'fim');
    CREATE TABLE IF NOT EXISTS capas (id INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT, tipo TEXT);
    CREATE TABLE IF NOT EXISTS textos (id INTEGER PRIMARY KEY AUTOINCREMENT, texto TEXT, md TEXT);
    """
)
db.execute("CREATE TABLE IF NOT EXISTS botoes (chave TEXT PRIMARY KEY, rotulo TEXT, cor TEXT, "
           "emoji_id TEXT, url TEXT)")
db.execute("INSERT OR IGNORE INTO botoes (chave, url) VALUES ('mais', 'https://t.me/addlist/jCBNrJ0sk5YyYmQx')")
db.commit()
db.execute("CREATE TABLE IF NOT EXISTS categorias (id INTEGER PRIMARY KEY, nome TEXT UNIQUE, en TEXT, es TEXT)")
if not db.execute("SELECT 1 FROM categorias").fetchone():
    db.executemany("INSERT INTO categorias VALUES (?,?,?,?)",
                   [(i, *c) for i, c in enumerate(CATS_PADRAO)])  # id = posição antiga dos botões
if "idioma" not in {r[1] for r in db.execute("PRAGMA table_info(usuarios)")}:
    db.execute("ALTER TABLE usuarios ADD COLUMN idioma TEXT")
db.commit()
_cols = {r[1] for r in db.execute("PRAGMA table_info(canais)")}
if "teclado" not in {r[1] for r in db.execute("PRAGMA table_info(envios)")}:
    db.execute("ALTER TABLE envios ADD COLUMN teclado TEXT")
for _col, _ddl in {
    "categoria": "TEXT DEFAULT '📦 Outros'",
    "criado_em": "TEXT",
    "aprovado": "INTEGER DEFAULT 1",
    "tipo": "TEXT DEFAULT 'channel'",
    "bloqueado": "INTEGER DEFAULT 0",
}.items():
    if _col not in _cols:
        db.execute(f"ALTER TABLE canais ADD COLUMN {_col} {_ddl}")
# chaves antigas -> novas
for _velha, _nova in (("horario", "horarios"), ("foto", "midia")):
    _v = db.execute("SELECT valor FROM config WHERE chave=?", (_velha,)).fetchone()
    if _v and not db.execute("SELECT 1 FROM config WHERE chave=?", (_nova,)).fetchone():
        db.execute("INSERT INTO config VALUES (?,?)", (_nova, _v[0]))
        if _nova == "midia" and _v[0]:
            db.execute("INSERT OR REPLACE INTO config VALUES ('midia_tipo','photo')")
# rodízio de capas e textos: a primeira vez, a capa e o texto atuais viram o item 1 de cada
def _conf(chave):
    r = db.execute("SELECT valor FROM config WHERE chave=?", (chave,)).fetchone()
    return r[0] if r else ""
if not db.execute("SELECT 1 FROM config WHERE chave='rodizio_ok'").fetchone():
    if _conf("midia") and not db.execute("SELECT 1 FROM capas").fetchone():
        db.execute("INSERT INTO capas (file_id, tipo) VALUES (?,?)", (_conf("midia"), _conf("midia_tipo") or "photo"))
    if _conf("descricao") and not db.execute("SELECT 1 FROM textos").fetchone():
        db.execute("INSERT INTO textos (texto, md) VALUES (?,?)", (_conf("descricao"), _conf("descricao_md")))
    db.execute("INSERT INTO config VALUES ('rodizio_ok','1')")
db.commit()

PADRAO = {
    "descricao": "🔥 Lista de canais\n\n🚀 Adicione seu canal na lista, é grátis e automático!",
    "midia": "",
    "rico": "0",
    "descricao_md": "",
    "midia_tipo": "",
    "horarios": "20:00",
    "dias": "0123456",
    "minimo": "100",
    "maximo": "30",
    "horas_apagar": "12",
    "moderacao": "0",
    "aceita": "canais",
    "colunas": "1",
    "cores": "nenhuma",
    "ordem": "rodizio",
    "fixar": "0",
    "proteger": "0",
    "limpar_avisos": "1",
    "ver_mais": "1",
    "avisos": "1",
    "inicio": "",
    "suporte": "",
    "giro": "0",
    "capa_modo": "rodizio",
    "capa_fixa": "",
    "impulsos": "3",
}
MAX_ROD = 10  # capas e textos guardados para o rodízio
# arrumação dos botões: largura de cada linha, repetida até acabar ("1-4" = 1, 2x2, 1, 2x2...)
LAYOUTS = {"1": "1 coluna", "2": "2 colunas", "3": "3 colunas", "1-4": "1 · 4 · 1", "1-2": "1 · 2 · 1"}
PADRAO_LINHAS = {"1": [1], "2": [2], "3": [3], "1-4": [1, 2, 2], "1-2": [1, 2]}
CAPA_MODOS = {"rodizio": "🔁 Rodízio", "fixa": "📌 Capa fixa", "sorteio": "🎲 Sortear"}


def itens(tabela: str):
    return db.execute(f"SELECT * FROM {tabela} ORDER BY id").fetchall()


def aplicar_giro() -> tuple[int, int, int, int]:
    """Põe como atuais a capa e o texto da vez. Devolve (capa nº, de quantas, texto nº, de quantos)."""
    n = int(cfg("giro") or 0)
    caps, txts = itens("capas"), itens("textos")
    modo = cfg("capa_modo")
    fixa = [c for c in caps if str(c["id"]) == cfg("capa_fixa")]
    if caps:
        if modo == "fixa" and fixa:
            c = fixa[0]
        elif modo == "sorteio":
            c = random.choice(caps)
        else:
            c = caps[n % len(caps)]
        set_cfg("midia", c["file_id"])
        set_cfg("midia_tipo", c["tipo"])
    else:
        set_cfg("midia", "")
        set_cfg("midia_tipo", "")
    if txts:
        t = txts[n % len(txts)]
        set_cfg("descricao", t["texto"])
        set_cfg("descricao_md", t["md"] or "")
    return (caps.index(c) + 1 if caps else 0, len(caps), n % len(txts) + 1 if txts else 0, len(txts))
NA_LISTA = "ativo=1 AND aprovado=1 AND bloqueado=0"


def cfg(chave: str) -> str:
    row = db.execute("SELECT valor FROM config WHERE chave=?", (chave,)).fetchone()
    return row["valor"] if row else PADRAO[chave]


def set_cfg(chave: str, valor: str) -> None:
    db.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (chave, valor))
    db.commit()


def ligado(chave: str) -> bool:
    return cfg(chave) == "1"


def canal(chat_id: int):
    return db.execute("SELECT * FROM canais WHERE chat_id=?", (chat_id,)).fetchone()


def agora() -> datetime:
    return datetime.now(TZ)


def contar(sql: str, *args) -> int:
    return db.execute(sql, args).fetchone()[0]


# ================================================================ utilidades de tela


def B(texto: str, dado: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(texto, callback_data=dado)


def U(texto: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(texto, url=url)


def kb(*linhas) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([list(l) for l in linhas if l])


def esc(t) -> str:
    return html.escape(str(t or ""))


def num(n) -> str:
    n = int(n or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.1f}k".replace(".0k", "k")
    return str(n)


def sim(chave: str) -> str:
    return "Sim" if ligado(chave) else "Não"


def eh_admin(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id == ADMIN_ID


async def tela(update: Update, texto: str, teclado: InlineKeyboardMarkup | None = None) -> None:
    """Mostra uma tela: edita a mensagem do botão tocado ou manda uma nova."""
    q = update.callback_query
    if q and q.message and q.message.text:
        try:
            await q.edit_message_text(texto, reply_markup=teclado, parse_mode=ParseMode.HTML,
                                      disable_web_page_preview=True)
            return
        except BadRequest as e:
            if "not modified" in str(e):
                return
    await update.effective_chat.send_message(texto, reply_markup=teclado, parse_mode=ParseMode.HTML,
                                             disable_web_page_preview=True)


async def avisar(bot, user_id: int | None, texto: str, teclado=None) -> None:
    if not user_id:
        return
    try:
        await bot.send_message(user_id, texto, reply_markup=teclado, parse_mode=ParseMode.HTML,
                               disable_web_page_preview=True)
    except TelegramError:
        pass  # a pessoa nunca deu /start no bot


async def avisar_admin(bot, texto: str, teclado=None, forcar: bool = False) -> None:
    if forcar or ligado("avisos"):
        await avisar(bot, ADMIN_ID, texto, teclado)


# ================================================================ idiomas (o que o público vê)
# O painel do dono continua em português. Cada usuário escolhe em 🌐 Language.

TXT = {
    "voltar": ("⬅️ Voltar", "⬅️ Back", "⬅️ Volver"),
    "inicio": ("🏠 Início", "🏠 Home", "🏠 Inicio"),
    "b_menu": ("🏠 Menu", "🏠 Menu", "🏠 Menú"),
    "tecl_ok": ("👇 O botão <b>Menu</b> fica fixo aqui embaixo: toque nele para abrir o menu a qualquer hora.",
                "👇 The <b>Menu</b> button stays down here: tap it to open the menu anytime.",
                "👇 El botón <b>Menú</b> queda fijo aquí abajo: tócalo para abrir el menú cuando quieras."),
    "aceita_canais": ("só canais", "channels only", "solo canales"),
    "aceita_grupos": ("só grupos", "groups only", "solo grupos"),
    "aceita_ambos": ("canais e grupos", "channels and groups", "canales y grupos"),
    "reg_acesso": ("❌ Não consegui acessar: {e}", "❌ I couldn't access it: {e}", "❌ No pude acceder: {e}"),
    "reg_bloq": ("⛔ <b>{t}</b> está bloqueado e não pode entrar na lista.",
                 "⛔ <b>{t}</b> is blocked and can't join the list.",
                 "⛔ <b>{t}</b> está bloqueado y no puede entrar en la lista."),
    "reg_tipo": ("❌ No momento a lista aceita {a}.", "❌ Right now the list accepts {a}.",
                 "❌ Por ahora la lista acepta {a}."),
    "reg_admin": ("❌ Me coloque como administrador primeiro.", "❌ Make me an admin first.",
                  "❌ Primero ponme como administrador."),
    "reg_perm": ("❌ Preciso das permissões de <b>publicar</b> e <b>apagar</b> mensagens no canal.",
                 "❌ I need permission to <b>post</b> and <b>delete</b> messages in the channel.",
                 "❌ Necesito permiso para <b>publicar</b> y <b>borrar</b> mensajes en el canal."),
    "reg_minimo": ("❌ <b>{t}</b> tem {n} membros. O mínimo para entrar na lista é {m}.",
                   "❌ <b>{t}</b> has {n} members. The minimum to join the list is {m}.",
                   "❌ <b>{t}</b> tiene {n} miembros. El mínimo para entrar en la lista es {m}."),
    "reg_link": ("❌ Não consegui um link. Me dê a permissão de <b>convidar usuários</b>.",
                 "❌ I couldn't get a link. Give me the <b>invite users</b> permission.",
                 "❌ No pude obtener un enlace. Dame el permiso de <b>invitar usuarios</b>."),
    "reg_ok": ("✅ <b>{t}</b> entrou na lista!\nEla sai nos horários: {h}.",
               "✅ <b>{t}</b> joined the list!\nThe list is posted at: {h} (Manaus time, UTC−4).",
               "✅ <b>{t}</b> entró en la lista!\nLa lista se publica a las: {h} (hora de Manaus, UTC−4)."),
    "reg_espera": ("⏳ <b>{t}</b> foi recebido e está aguardando aprovação.",
                   "⏳ <b>{t}</b> was received and is awaiting approval.",
                   "⏳ <b>{t}</b> fue recibido y está esperando aprobación."),
    "regra_saida": (
        "ℹ️ Para sair, use 🚪 Remover canal em 📋 Meus canais. Se você me tirar da administração "
        "ou apagar a lista antes da hora, o canal sai da lista sozinho.",
        "ℹ️ To leave, use 🚪 Remove channel in 📋 My channels. If you remove me as admin "
        "or delete the list before its time, the channel leaves the list automatically.",
        "ℹ️ Para salir, usa 🚪 Quitar canal en 📋 Mis canales. Si me quitas de administrador "
        "o borras la lista antes de tiempo, el canal sale de la lista automáticamente."),
    "escolha_cat": ("📂 Escolha a categoria:", "📂 Choose the category:", "📂 Elige la categoría:"),
    "aviso_saida": (
        "⚠️ <b>{t}</b> foi removido da lista de divulgação.\n\nMotivo: {m}\n\n"
        "A partir de agora o link do seu canal deixa de aparecer nas listas e no site{c}. "
        "Para voltar, fale com o suporte.",
        "⚠️ <b>{t}</b> was removed from the promotion list.\n\nReason: {m}\n\n"
        "From now on your channel link no longer shows in the lists or on the site{c}. "
        "To come back, contact support.",
        "⚠️ <b>{t}</b> fue quitado de la lista de difusión.\n\nMotivo: {m}\n\n"
        "A partir de ahora el enlace de tu canal deja de aparecer en las listas y en el sitio{c}. "
        "Para volver, habla con soporte."),
    "convite_off": (", e o link de convite que eu criei foi desativado",
                    ", and the invite link I created was disabled",
                    ", y el enlace de invitación que creé fue desactivado"),
    "mot_admin": ("o bot foi tirado da administração do canal.", "the bot was removed as channel admin.",
                  "el bot fue quitado de la administración del canal."),
    "mot_apagou": ("a lista foi apagada do canal antes da hora, sem autorização.",
                   "the list was deleted from the channel before its time, without permission.",
                   "la lista fue borrada del canal antes de tiempo, sin autorización."),
    "nao_admin": ("⚠️ <b>{t}</b> saiu da lista: não sou mais administrador.",
                  "⚠️ <b>{t}</b> left the list: I'm no longer an admin.",
                  "⚠️ <b>{t}</b> salió de la lista: ya no soy administrador."),
    "aprovado": ("✅ <b>{t}</b> foi aprovado e já está na lista!",
                 "✅ <b>{t}</b> was approved and is already on the list!",
                 "✅ ¡<b>{t}</b> fue aprobado y ya está en la lista!"),
    "reprovado": ("❌ <b>{t}</b> não foi aprovado para a lista.", "❌ <b>{t}</b> was not approved for the list.",
                  "❌ <b>{t}</b> no fue aprobado para la lista."),
    "impulso_tit": ("🚀 <b>Impulsos desta lista ({n})</b>\nSeu canal → onde apareceu",
                    "🚀 <b>Boosts in this list ({n})</b>\nYour channel → where it showed up",
                    "🚀 <b>Impulsos de esta lista ({n})</b>\nTu canal → dónde apareció"),
    "add_canal": ("➕ Adicionar meu canal", "➕ Add my channel", "➕ Añadir mi canal"),
    "add_grupo": ("➕ Adicionar meu grupo", "➕ Add my group", "➕ Añadir mi grupo"),
    "resumo": ("📊 <b>{n}</b> na lista · <b>{m}</b> membros somados\n🕗 A lista sai às <b>{h}</b>",
               "📊 <b>{n}</b> on the list · <b>{m}</b> members in total\n"
               "🕗 The list is posted at <b>{h}</b> (Manaus time, UTC−4)",
               "📊 <b>{n}</b> en la lista · <b>{m}</b> miembros en total\n"
               "🕗 La lista se publica a las <b>{h}</b> (hora de Manaus, UTC−4)"),
    "boas_vindas": ("Descubra canais e divulgue o seu de graça.", "Discover channels and promote yours for free.",
                    "Descubre canales y promociona el tuyo gratis."),
    "b_completa": ("🌐 Ver a lista completa", "🌐 See the full list", "🌐 Ver la lista completa"),
    "b_cats": ("📂 Categorias", "📂 Categories", "📂 Categorías"),
    "b_pop": ("🔥 Populares", "🔥 Popular", "🔥 Populares"),
    "b_rec": ("🆕 Recentes", "🆕 Recent", "🆕 Recientes"),
    "b_busca": ("🔍 Buscar", "🔍 Search", "🔍 Buscar"),
    "b_meus": ("📋 Meus canais", "📋 My channels", "📋 Mis canales"),
    "b_ajuda": ("ℹ️ Como funciona", "ℹ️ How it works", "ℹ️ Cómo funciona"),
    "b_suporte": ("📞 Suporte", "📞 Support", "📞 Soporte"),
    "ajuda": (
        "ℹ️ <b>Como funciona</b>\n\n"
        "1️⃣ Toque em <b>➕ Adicionar</b> e escolha o seu canal ou grupo.\n"
        "2️⃣ Confirme as permissões que o bot pede.\n"
        "3️⃣ Pronto! Você recebe a confirmação aqui e escolhe a categoria.\n\n"
        "✅ Aceitamos: <b>{a}</b>\n👥 Mínimo de membros: <b>{m}</b>\n"
        "🕗 A lista sai às <b>{h}</b> ({d}) e some depois de <b>{x} h</b>.\n"
        "🔄 Se houver muitos canais, eles se revezam, para todo mundo aparecer.\n\n"
        "🚪 Para sair, use <b>📋 Meus canais</b> ou me tire do canal.\n"
        "💡 Em qualquer conversa, digite <code>@{bot} nome</code> para buscar canais.",
        "ℹ️ <b>How it works</b>\n\n"
        "1️⃣ Tap <b>➕ Add</b> and pick your channel or group.\n"
        "2️⃣ Confirm the permissions the bot asks for.\n"
        "3️⃣ Done! You get the confirmation here and choose the category.\n\n"
        "✅ We accept: <b>{a}</b>\n👥 Minimum members: <b>{m}</b>\n"
        "🕗 The list is posted at <b>{h}</b> (Manaus time, UTC−4; {d}) and disappears after <b>{x} h</b>.\n"
        "🔄 If there are many channels, they take turns so everyone shows up.\n\n"
        "🚪 To leave, use <b>📋 My channels</b> or remove me from the channel.\n"
        "💡 In any chat, type <code>@{bot} name</code> to search channels.",
        "ℹ️ <b>Cómo funciona</b>\n\n"
        "1️⃣ Toca <b>➕ Añadir</b> y elige tu canal o grupo.\n"
        "2️⃣ Confirma los permisos que pide el bot.\n"
        "3️⃣ ¡Listo! Recibes la confirmación aquí y eliges la categoría.\n\n"
        "✅ Aceptamos: <b>{a}</b>\n👥 Mínimo de miembros: <b>{m}</b>\n"
        "🕗 La lista se publica a las <b>{h}</b> (hora de Manaus, UTC−4; {d}) y desaparece después de <b>{x} h</b>.\n"
        "🔄 Si hay muchos canales, se turnan para que todos aparezcan.\n\n"
        "🚪 Para salir, usa <b>📋 Mis canales</b> o quítame del canal.\n"
        "💡 En cualquier chat, escribe <code>@{bot} nombre</code> para buscar canales."),
    "todos_dias": ("todos os dias", "every day", "todos los días"),
    "nenhum_dia": ("nenhum dia", "no days", "ningún día"),
    "cats_t": ("📂 <b>Categorias</b>\n\nEscolha uma:", "📂 <b>Categories</b>\n\nPick one:",
               "📂 <b>Categorías</b>\n\nElige una:"),
    "cat_n": ("{n} na lista. Toque para entrar:", "{n} on the list. Tap to join:", "{n} en la lista. Toca para entrar:"),
    "cat_vazia": ("Nada nesta categoria ainda.", "Nothing in this category yet.", "Nada en esta categoría todavía."),
    "pop_t": ("🔥 <b>Populares</b>", "🔥 <b>Popular</b>", "🔥 <b>Populares</b>"),
    "pop_s": ("Os que têm mais membros:", "The ones with the most members:", "Los que tienen más miembros:"),
    "rec_t": ("🆕 <b>Recentes</b>", "🆕 <b>Recent</b>", "🆕 <b>Recientes</b>"),
    "rec_s": ("Os últimos que entraram:", "The latest to join:", "Los últimos en entrar:"),
    "nada": ("Nada ainda.", "Nothing yet.", "Nada todavía."),
    "busca_t": ("🔍 <b>Buscar</b>\n\nEscolha uma categoria ou toque em <b>Buscar em tudo</b> "
                "e digite uma palavra-chave (ex.: kindle, inglês, IA).",
                "🔍 <b>Search</b>\n\nPick a category or tap <b>Search everything</b> "
                "and type a keyword (e.g. kindle, english, AI).",
                "🔍 <b>Buscar</b>\n\nElige una categoría o toca <b>Buscar en todo</b> "
                "y escribe una palabra clave (ej.: kindle, inglés, IA)."),
    "b_tudo": ("🔎 Buscar em tudo", "🔎 Search everything", "🔎 Buscar en todo"),
    "res_n": ("🔍 Resultados para <b>{t}</b>: {n}", "🔍 Results for <b>{t}</b>: {n}", "🔍 Resultados para <b>{t}</b>: {n}"),
    "res_0": ("🔍 Nada encontrado para <b>{t}</b>.", "🔍 Nothing found for <b>{t}</b>.",
              "🔍 No se encontró nada para <b>{t}</b>."),
    "b_nova_busca": ("🔍 Nova busca", "🔍 New search", "🔍 Nueva búsqueda"),
    "st_bloq": ("⛔ Bloqueado", "⛔ Blocked", "⛔ Bloqueado"),
    "st_lista": ("✅ Na lista", "✅ On the list", "✅ En la lista"),
    "st_espera": ("⏳ Aguardando aprovação", "⏳ Awaiting approval", "⏳ Esperando aprobación"),
    "st_fora": ("⏸️ Fora da lista", "⏸️ Off the list", "⏸️ Fuera de la lista"),
    "meus_vazio": ("📋 <b>Meus canais</b>\n\nVocê ainda não tem nada aqui.\nToque em ➕ para adicionar.",
                   "📋 <b>My channels</b>\n\nYou don't have anything here yet.\nTap ➕ to add one.",
                   "📋 <b>Mis canales</b>\n\nTodavía no tienes nada aquí.\nToca ➕ para añadir."),
    "meus_t": ("📋 <b>Meus canais</b>\n\nToque para gerenciar:", "📋 <b>My channels</b>\n\nTap to manage:",
               "📋 <b>Mis canales</b>\n\nToca para gestionar:"),
    "ficha": ("Status: {s}\nCategoria: {c}\nMembros: {m}\nÚltima vez na lista: {u}",
              "Status: {s}\nCategory: {c}\nMembers: {m}\nLast time on the list: {u}",
              "Estado: {s}\nCategoría: {c}\nMiembros: {m}\nÚltima vez en la lista: {u}"),
    "ainda_nao": ("ainda não", "not yet", "todavía no"),
    "nao_achado": ("❌ Não encontrado.", "❌ Not found.", "❌ No encontrado."),
    "b_remover": ("🚪 Remover canal", "🚪 Remove channel", "🚪 Quitar canal"),
    "b_volta_lista": ("↩️ Voltar para a lista", "↩️ Back on the list", "↩️ Volver a la lista"),
    "b_abrir": ("🔗 Abrir", "🔗 Open", "🔗 Abrir"),
    "b_mudar_cat": ("📂 Mudar categoria", "📂 Change category", "📂 Cambiar categoría"),
    "so_dono": ("❌ Só o dono do canal pode fazer isso.", "❌ Only the channel owner can do this.",
                "❌ Solo el dueño del canal puede hacer esto."),
    "cat_de": ("📂 Categoria de <b>{t}</b>:", "📂 Category for <b>{t}</b>:", "📂 Categoría de <b>{t}</b>:"),
    "sair_conf": (
        "🚪 <b>Remover {t} da lista?</b>\n\nEu apago a lista que está no seu canal agora, desativo o link de "
        "convite que criei e saio do canal. Seu canal deixa de aparecer nas listas e no site.\n\n"
        "Para voltar depois, é só me pôr de administrador de novo.",
        "🚪 <b>Remove {t} from the list?</b>\n\nI'll delete the list that's in your channel now, disable the "
        "invite link I created and leave the channel. Your channel stops showing in the lists and on the site.\n\n"
        "To come back later, just make me an admin again.",
        "🚪 <b>¿Quitar {t} de la lista?</b>\n\nBorro la lista que está ahora en tu canal, desactivo el enlace "
        "de invitación que creé y salgo del canal. Tu canal deja de aparecer en las listas y en el sitio.\n\n"
        "Para volver después, solo ponme de administrador otra vez."),
    "b_sim_remover": ("✅ Sim, remover", "✅ Yes, remove", "✅ Sí, quitar"),
    "b_nao_voltar": ("⬅️ Não, voltar", "⬅️ No, go back", "⬅️ No, volver"),
    "removido": ("✅ <b>{t}</b> foi removido da lista e eu saí do canal.",
                 "✅ <b>{t}</b> was removed from the list and I left the channel.",
                 "✅ <b>{t}</b> fue quitado de la lista y salí del canal."),
    "area_dono": ("❌ Área só do dono do bot.", "❌ Bot owner only.", "❌ Solo para el dueño del bot."),
    "add_uso": ("Use: /add @seucanal", "Usage: /add @yourchannel", "Uso: /add @tucanal"),
    "add_naoachei": ("❌ Não achei: {e}", "❌ Not found: {e}", "❌ No lo encontré: {e}"),
    "add_soadmin": ("❌ Só um administrador do canal pode inscrevê-lo.", "❌ Only a channel admin can register it.",
                    "❌ Solo un administrador del canal puede inscribirlo."),
    "inscritos": ("inscritos", "subscribers", "suscriptores"),
    "membros": ("membros", "members", "miembros"),
    "b_entrar": ("➡️ Entrar", "➡️ Join", "➡️ Entrar"),
    "inline_busca": ('Canais e grupos: "{t}"', 'Channels and groups: "{t}"', 'Canales y grupos: "{t}"'),
    "inline_lista": ("Canais da lista", "Channels on the list", "Canales de la lista"),
    "lang_t": ("🌐 <b>Language</b>\n\nEscolha o idioma · Choose your language · Elige tu idioma",) * 3,
}
LINGUAS = ("pt", "en", "es")


def T(lg: str, chave: str, **kw) -> str:
    t = TXT[chave][LINGUAS.index(lg) if lg in LINGUAS else 0]
    return t.format(**kw) if kw else t


def idioma_do_codigo(codigo: str | None) -> str:
    c = (codigo or "").lower()
    return "es" if c.startswith("es") else "en" if c and not c.startswith("pt") else "pt"


def lang_de(user_id: int | None, codigo: str | None = None) -> str:
    r = db.execute("SELECT idioma FROM usuarios WHERE user_id=?", (user_id,)).fetchone() if user_id else None
    return (r and r[0]) or idioma_do_codigo(codigo)


def L(update: Update) -> str:
    u = update.effective_user
    return lang_de(u.id, u.language_code) if u else "pt"


# ---------------------------------------------------------------- categorias (o dono cria e exclui)


def cats() -> list:
    return db.execute("SELECT * FROM categorias ORDER BY id").fetchall()


def cat_por_id(i) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM categorias WHERE id=?", (i,)).fetchone()


def nome_cat(nome: str | None, lg: str = "pt") -> str:
    """Nome da categoria no idioma de quem vê (no banco do canal fica o nome em português)."""
    if lg == "pt" or not nome:
        return nome or ""
    r = db.execute("SELECT * FROM categorias WHERE nome=?", (nome,)).fetchone()
    return (r and r[lg]) or nome


def paginar(rows, pagina: int, prefixo: str, voltar: str, rotulo, dado=None, lg: str = "pt"):
    """Monta botões de uma página de canais + navegação."""
    total = len(rows)
    paginas = max(1, -(-total // POR_PAGINA))
    pagina = max(0, min(pagina, paginas - 1))
    fatia = rows[pagina * POR_PAGINA:(pagina + 1) * POR_PAGINA]
    linhas = []
    for r in fatia:
        linhas.append([B(rotulo(r), dado(r))] if dado else [U(rotulo(r), r["link"])])
    nav = []
    if pagina > 0:
        nav.append(B("◀️", f"{prefixo}:{pagina - 1}"))
    if paginas > 1:
        nav.append(B(f"{pagina + 1}/{paginas}", "nada"))
    if pagina < paginas - 1:
        nav.append(B("▶️", f"{prefixo}:{pagina + 1}"))
    if nav:
        linhas.append(nav)
    linhas.append([B(T(lg, "voltar"), voltar), B(T(lg, "inicio"), "menu")])
    return InlineKeyboardMarkup(linhas)


def icone(r) -> str:
    return "👥" if r["tipo"] != ChatType.CHANNEL else "📢"


def rotulo_canal(r) -> str:
    return f"{r['titulo'][:40]} · 👥 {num(r['membros'])}"


# ================================================================ registro de canais e usuários


async def registrar_usuario(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u, chat = update.effective_user, update.effective_chat
    if u and chat and chat.type == ChatType.PRIVATE:
        novo = not db.execute("SELECT 1 FROM usuarios WHERE user_id=?", (u.id,)).fetchone()
        db.execute(
            """INSERT INTO usuarios (user_id, nome, username, criado_em) VALUES (?,?,?,?) ON CONFLICT(user_id)
               DO UPDATE SET nome=excluded.nome, username=excluded.username""",
            (u.id, u.full_name, u.username, agora().isoformat()),
        )
        db.execute("UPDATE usuarios SET idioma=? WHERE user_id=? AND idioma IS NULL",
                   (idioma_do_codigo(u.language_code), u.id))
        db.commit()
        if novo and u.id != ADMIN_ID:
            arroba = f" (@{esc(u.username)})" if u.username else ""
            await avisar_admin(context.bot,
                               f"🆕 <b>Novo usuário!</b>\n\n👤 {esc(u.full_name)}{arroba}\n🆔 <code>{u.id}</code>\n\n"
                               f"👥 Total de usuários: {contar('SELECT COUNT(*) FROM usuarios')}")


async def link_do_canal(bot, chat_id: int) -> str | None:
    chat = await bot.get_chat(chat_id)
    if chat.username:
        return f"https://t.me/{chat.username}"
    if chat.invite_link:
        return chat.invite_link
    try:
        return (await bot.create_chat_invite_link(chat_id)).invite_link
    except TelegramError:
        return None


def aceita_tipo(tipo: str) -> bool:
    a = cfg("aceita")
    return a == "ambos" or (a == "canais") == (tipo == ChatType.CHANNEL)


async def registrar(bot, chat_id: int, dono_id: int | None) -> tuple[bool, str]:
    """Valida e grava o canal/grupo. Devolve (deu_certo, mensagem para o dono)."""
    try:
        chat = await bot.get_chat(chat_id)
        eu = await bot.get_chat_member(chat_id, bot.id)
        membros = await bot.get_chat_member_count(chat_id)
    except TelegramError as e:
        return False, T(lang_de(dono_id), "reg_acesso", e=esc(e.message))
    lg = lang_de(dono_id)

    antigo = canal(chat_id)
    if antigo and antigo["bloqueado"]:
        return False, T(lg, "reg_bloq", t=esc(chat.title))
    if not aceita_tipo(chat.type):
        return False, T(lg, "reg_tipo", a=T(lg, "aceita_" + cfg("aceita")))
    if eu.status != ChatMemberStatus.ADMINISTRATOR:
        return False, T(lg, "reg_admin")
    if chat.type == ChatType.CHANNEL and not (eu.can_post_messages and eu.can_delete_messages):
        return False, T(lg, "reg_perm")

    minimo = int(cfg("minimo"))
    if membros < minimo:
        return False, T(lg, "reg_minimo", t=esc(chat.title), n=membros, m=minimo)

    link = await link_do_canal(bot, chat_id)
    if not link:
        return False, T(lg, "reg_link")

    aprovado = 0 if ligado("moderacao") else 1
    db.execute(
        """INSERT INTO canais (chat_id, titulo, link, membros, dono_id, ativo, criado_em, aprovado, tipo)
           VALUES (?,?,?,?,?,1,?,?,?)
           ON CONFLICT(chat_id) DO UPDATE SET titulo=excluded.titulo, link=excluded.link,
           membros=excluded.membros, tipo=excluded.tipo,
           dono_id=COALESCE(excluded.dono_id, canais.dono_id), ativo=1""",
        (chat_id, chat.title, link, membros, dono_id, agora().isoformat(), aprovado, chat.type),
    )
    db.commit()
    r = canal(chat_id)

    if r["aprovado"]:
        if not antigo:
            await avisar_admin(bot, f"🆕 {icone(r)} <b>{esc(r['titulo'])}</b> entrou na lista "
                                    f"({num(membros)} membros).")
        return True, T(lg, "reg_ok", t=esc(chat.title), h=cfg("horarios")) + "\n\n" + T(lg, "regra_saida")
    if not antigo:
        await avisar_admin(bot, tela_pendente_texto(r), teclado_pendente(chat_id), forcar=True)
    return True, T(lg, "reg_espera", t=esc(chat.title)) + "\n\n" + T(lg, "regra_saida")


async def pos_registro(bot, chat_id: int, dono_id: int | None, ok: bool, msg: str) -> None:
    """Avisa o dono e, se deu certo, pede a categoria."""
    if ok:
        lg = lang_de(dono_id)
        await avisar(bot, dono_id, msg + "\n\n" + T(lg, "escolha_cat"), teclado_categorias(chat_id, lg))
    else:
        await avisar(bot, dono_id, msg)


def teclado_categorias(chat_id: int, lg: str = "pt") -> InlineKeyboardMarkup:
    botoes = [B(nome_cat(c["nome"], lg), f"pc:{chat_id}:{c['id']}") for c in cats()]
    return InlineKeyboardMarkup([botoes[i:i + 2] for i in range(0, len(botoes), 2)])


async def mudou_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    mcm = update.my_chat_member
    if mcm.chat.type not in (ChatType.CHANNEL, ChatType.SUPERGROUP, ChatType.GROUP):
        return
    novo = mcm.new_chat_member.status
    quem = mcm.from_user.id if mcm.from_user else None

    if novo == ChatMemberStatus.ADMINISTRATOR:
        ok, msg = await registrar(context.bot, mcm.chat.id, quem)
        await pos_registro(context.bot, mcm.chat.id, quem, ok, msg)
    elif novo in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED, ChatMemberStatus.MEMBER):
        await tirar_da_lista(context.bot, mcm.chat.id, "mot_admin", "me tirou da administração.")


# ================================================================ telas de quem usa


def botoes_adicionar(bot, lg: str = "pt") -> list:
    base = f"https://t.me/{bot.username}"
    canal_url = (f"{base}?startchannel&admin=post_messages+delete_messages"
                 "+edit_messages+invite_users")
    grupo_url = f"{base}?startgroup&admin=delete_messages+pin_messages+invite_users"
    a = cfg("aceita")
    linha = []
    if a in ("canais", "ambos"):
        linha.append(U(T(lg, "add_canal"), canal_url))
    if a in ("grupos", "ambos"):
        linha.append(U(T(lg, "add_grupo"), grupo_url))
    return linha


def url_suporte() -> str | None:
    s = cfg("suporte").strip()
    if not s:
        return None
    return f"https://t.me/{s[1:]}" if s.startswith("@") else s


async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("esperando", None)
    lg = L(update)
    total, membros = db.execute(
        f"SELECT COUNT(*), COALESCE(SUM(membros),0) FROM canais WHERE {NA_LISTA}").fetchone()
    resumo = T(lg, "resumo", n=total, m=num(membros), h=cfg("horarios"))
    if cfg("inicio") and lg == "pt":  # o texto de boas-vindas do painel é em português
        texto = f"{esc(cfg('inicio'))}\n\n{resumo}"
    else:
        texto = f"🌍 <b>{esc(context.bot.first_name)}</b>\n\n{T(lg, 'boas_vindas')}\n\n{resumo}"
    sup = url_suporte()
    teclado = kb(
        botoes_adicionar(context.bot, lg),
        [InlineKeyboardButton(T(lg, "b_completa"), web_app=WebAppInfo(WEB_URL))],
        [B(T(lg, "b_cats"), "cats"), B(T(lg, "b_pop"), "pop:0")],
        [B(T(lg, "b_rec"), "rec:0"), B(T(lg, "b_busca"), "busca")],
        [B(T(lg, "b_meus"), "meus"), B(T(lg, "b_ajuda"), "ajuda")],
        [U(T(lg, "b_suporte"), sup), B("🌐 Language", "lang")] if sup else [B("🌐 Language", "lang")],
        [B("⚙️ Painel do dono", "adm")] if eh_admin(update) else None,
    )
    await tela(update, texto, teclado)


async def ajuda(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lg = L(update)
    texto = T(lg, "ajuda", a=T(lg, "aceita_" + cfg("aceita")), m=cfg("minimo"), h=cfg("horarios"),
              d=texto_dias(lg), x=cfg("horas_apagar"), bot=esc(context.bot.username))
    await tela(update, texto, kb([B(T(lg, "inicio"), "menu")]))


async def tela_idioma(update: Update) -> None:
    lg = L(update)
    await tela(update, T(lg, "lang_t"),
               kb(*([B(("✅ " if k == lg else "") + v, f"setlang:{k}")] for k, v in IDIOMAS.items())))


async def categorias(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    contagem = dict(db.execute(
        f"SELECT categoria, COUNT(*) FROM canais WHERE {NA_LISTA} GROUP BY categoria").fetchall())
    lg = L(update)
    botoes = [B(f"{nome_cat(c['nome'], lg)} ({contagem.get(c['nome'], 0)})", f"cat:{c['id']}:0") for c in cats()]
    linhas = [botoes[i:i + 2] for i in range(0, len(botoes), 2)]
    linhas.append([B(T(lg, "inicio"), "menu")])
    await tela(update, T(lg, "cats_t"), InlineKeyboardMarkup(linhas))


async def lista_categoria(update: Update, context: ContextTypes.DEFAULT_TYPE, i: int, pagina: int) -> None:
    c = cat_por_id(i)
    if not c:  # categoria excluída
        await categorias(update, context)
        return
    lg = L(update)
    rows = db.execute(
        f"SELECT * FROM canais WHERE {NA_LISTA} AND categoria=? ORDER BY membros DESC",
        (c["nome"],)).fetchall()
    texto = f"{nome_cat(c['nome'], lg)}\n\n" + (T(lg, "cat_n", n=len(rows)) if rows else T(lg, "cat_vazia"))
    await tela(update, texto, paginar(rows, pagina, f"cat:{i}", "cats", rotulo_canal, lg=lg))


async def populares(update: Update, pagina: int) -> None:
    lg = L(update)
    rows = db.execute(f"SELECT * FROM canais WHERE {NA_LISTA} ORDER BY membros DESC").fetchall()
    texto = T(lg, "pop_t") + "\n\n" + (T(lg, "pop_s") if rows else T(lg, "nada"))
    await tela(update, texto, paginar(rows, pagina, "pop", "menu", rotulo_canal, lg=lg))


async def recentes(update: Update, pagina: int) -> None:
    lg = L(update)
    rows = db.execute(f"SELECT * FROM canais WHERE {NA_LISTA} ORDER BY criado_em DESC").fetchall()
    texto = T(lg, "rec_t") + "\n\n" + (T(lg, "rec_s") if rows else T(lg, "nada"))
    await tela(update, texto, paginar(rows, pagina, "rec", "menu", rotulo_canal, lg=lg))


async def pedir_busca(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["esperando"] = "busca"  # quem preferir ainda pode mandar o nome aqui
    def S(rotulo, termo=""):
        return InlineKeyboardButton(rotulo, switch_inline_query_current_chat=termo)
    lg = L(update)
    bts = [S(nome_cat(c["nome"], lg), nome_cat(c["nome"], lg)) for c in cats()]
    await tela(update, T(lg, "busca_t"),
               InlineKeyboardMarkup([[S(T(lg, "b_tudo"))]]
                                    + [bts[i:i + 2] for i in range(0, len(bts), 2)]
                                    + [[B(T(lg, "inicio"), "menu")]]))


async def resultado_busca(update: Update, termo: str) -> None:
    rows = db.execute(
        f"SELECT * FROM canais WHERE {NA_LISTA} AND titulo LIKE ? ORDER BY membros DESC LIMIT 40",
        (f"%{termo}%",)).fetchall()
    lg = L(update)
    texto = (T(lg, "res_n", t=esc(termo), n=len(rows)) if rows else T(lg, "res_0", t=esc(termo)))
    linhas = [[U(rotulo_canal(r), r["link"])] for r in rows[:POR_PAGINA]]
    linhas.append([B(T(lg, "b_nova_busca"), "busca"), B(T(lg, "inicio"), "menu")])
    await tela(update, texto, InlineKeyboardMarkup(linhas))


# ---------------------------------------------------------------- meus canais


def status_de(r, lg: str = "pt") -> str:
    if r["bloqueado"]:
        return T(lg, "st_bloq")
    if r["ativo"] and r["aprovado"]:
        return T(lg, "st_lista")
    if r["ativo"]:
        return T(lg, "st_espera")
    return T(lg, "st_fora")


async def meus_canais(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lg = L(update)
    rows = db.execute("SELECT * FROM canais WHERE dono_id=? ORDER BY titulo",
                      (update.effective_user.id,)).fetchall()
    if not rows:
        await tela(update, T(lg, "meus_vazio"),
                   kb(botoes_adicionar(context.bot, lg), [B(T(lg, "inicio"), "menu")]))
        return
    linhas = [[B(f"{status_de(r)[:1]} {r['titulo'][:40]}", f"meu:{r['chat_id']}")] for r in rows]
    linhas.append(botoes_adicionar(context.bot, lg))
    linhas.append([B(T(lg, "inicio"), "menu")])
    await tela(update, T(lg, "meus_t"), InlineKeyboardMarkup(linhas))


def dono_ou_admin(update: Update, r) -> bool:
    return r is not None and (r["dono_id"] == update.effective_user.id or eh_admin(update))


def ficha(r, lg: str = "pt") -> str:
    ultimo = r["ultimo_envio"][:16].replace("T", " ") if r["ultimo_envio"] else T(lg, "ainda_nao")
    return (f"{icone(r)} <b>{esc(r['titulo'])}</b>\n\n"
            + T(lg, "ficha", s=status_de(r, lg), c=esc(nome_cat(r["categoria"], lg)),
                m=num(r["membros"]), u=ultimo))


async def meu_canal(update: Update, chat_id: int) -> None:
    lg = L(update)
    r = canal(chat_id)
    if not dono_ou_admin(update, r):
        await tela(update, T(lg, "nao_achado"), kb([B(T(lg, "b_meus"), "meus")]))
        return
    if r["bloqueado"]:
        acao = None
    elif r["ativo"]:
        acao = [B(T(lg, "b_remover"), f"sair:{chat_id}")]
    else:
        acao = [B(T(lg, "b_volta_lista"), f"volta:{chat_id}")]
    await tela(update, ficha(r, lg) + ("\n\n" + T(lg, "regra_saida") if r["ativo"] else ""), kb(
        [U(T(lg, "b_abrir"), r["link"])],
        [B(T(lg, "b_mudar_cat"), f"setcat:{chat_id}")],
        acao,
        [B(T(lg, "voltar"), "meus"), B(T(lg, "inicio"), "menu")],
    ))


# ================================================================ painel do dono


def texto_dias(lg: str = "pt") -> str:
    d = cfg("dias")
    if len(d) == 7:
        return T(lg, "todos_dias")
    return ", ".join(DIAS_L[lg][int(i)] for i in sorted(d)) or T(lg, "nenhum_dia")


async def painel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("esperando", None)
    pend = contar("SELECT COUNT(*) FROM canais WHERE ativo=1 AND aprovado=0 AND bloqueado=0")
    n_canais = contar(f"SELECT COUNT(*) FROM canais WHERE {NA_LISTA} AND tipo='channel'")
    n_grupos = contar(f"SELECT COUNT(*) FROM canais WHERE {NA_LISTA} AND tipo!='channel'")
    texto = (
        "⚙️ <b>Painel do dono</b>\n\n"
        f"👤 Usuários: {contar('SELECT COUNT(*) FROM usuarios')}\n"
        f"📢 Canais aprovados: {n_canais} · 👥 Grupos: {n_grupos}\n"
        f"⏳ Aguardando aprovação: {pend}\n\n"
        f"🧭 Aceita: {ACEITA[cfg('aceita')]}\n"
        f"👥 Mínimo de inscritos: {cfg('minimo')}\n"
        f"🔢 Botões por lista: {cfg('maximo')} · ▦ Arrumação: {LAYOUTS[cfg('colunas')]}\n"
        f"🔀 Organização: {ORDEM[cfg('ordem')]}\n"
        f"🕒 Horários: {cfg('horarios')}\n"
        f"📅 Dias: {texto_dias()}\n"
        f"📌 Fixar: {sim('fixar')} · 🔒 Proteger: {sim('proteger')}\n"
        f"🗑️ Apaga após: {cfg('horas_apagar')} h"
    )
    await tela(update, texto, kb(
        [B("📤 Publicar lista agora", "pub")],
        [B(f"✅ Aprovar canais e grupos ({pend})", "pend")],
        [B(f"🧭 Aceita: {ACEITA[cfg('aceita')]}", "cy:aceita")],
        [B("🕒 Horários", "cfg:horarios"), B("📅 Dias da semana", "dias")],
        [B("👥 Mín. inscritos", "cfg:minimo"), B("🔢 Botões por lista", "cfg:maximo")],
        [B(f"▦ {LAYOUTS[cfg('colunas')]}", "cy:colunas"), B(f"🔀 {ORDEM[cfg('ordem')]}", "cy:ordem")],
        [B(f"📌 Fixar: {sim('fixar')}", "tg:fixar"), B(f"🔒 Proteger: {sim('proteger')}", "tg:proteger")],
        [B(f"🧹 Apagar avisos do canal (fixou, trocou foto...): {sim('limpar_avisos')}", "tg:limpar_avisos")],
        [B(f"📝 Textos ({len(itens('textos'))}/{MAX_ROD})", "txts"),
         B(f"🖼️ Capas ({len(itens('capas'))}/{MAX_ROD})", "caps")],
        [B("🔗 Meus botões (links)", "bts"), B(f"📂 Ver mais: {sim('ver_mais')}", "tg:ver_mais")],
        [B(f"🎨 Cores: {CORES[tema_cores()]}", "cores"), B(f"✨ Texto rico: {sim('rico')}", "tg:rico")],
        [B("🏠 Página inicial", "cfg:inicio"), B(f"📞 Suporte: {'ligado' if cfg('suporte') else 'desligado'}", "cfg:suporte")],
        [B(f"🗑️ Apagar após: {cfg('horas_apagar')} h", "cfg:horas_apagar"), B(f"💬 Avisos: {sim('avisos')}", "tg:avisos")],
        [B(f"🛡️ Aprovação manual: {sim('moderacao')}", "tg:moderacao"),
         B(f"🚀 Impulsos: {cfg('impulsos') if cfg('impulsos') != '0' else 'desligado'}", "cy:impulsos")],
        [B("📢 Canais do bot", "lst:c:0"), B("👥 Grupos do bot", "lst:g:0")],
        [B("🔄 Verificar links e nomes", "verif")],
        [B("👁️ Prévia da lista", "previa"), B("🧹 Excluir listas postadas", "limp")],
        [B("✏️ Editar botões da lista", "ed"), B(f"📂 Categorias ({len(cats())})", "catadm")],
        [B("📣 Enviar anúncio", "anun"), B("📄 Exportar usuários", "exp")],
        [B("📊 Estatísticas", "stats"), B("⬅️ Menu inicial", "menu")],
    ))


CAMPOS = {
    "horarios": ("🕒 Horários", "os horários separados por vírgula, por exemplo <b>08:00, 20:00</b> (até 6)"),
    "minimo": ("👥 Mínimo de inscritos", "o mínimo de membros (ex: <b>100</b>)"),
    "maximo": ("🔢 Botões por lista", "quantos canais cabem na lista, de 2 a 90 (ex: <b>30</b>)"),
    "horas_apagar": ("🗑️ Apagar após", "depois de quantas horas a lista some, de 1 a 48 (ex: <b>12</b>)"),
    "descricao": ("📝 Texto da lista", "o novo texto da lista (até 900 caracteres)"),
    "midia": ("🖼️ Mídia", "uma <b>foto</b>, <b>vídeo</b> ou <b>GIF</b> para ir junto da lista"),
    "inicio": ("🏠 Página inicial", "o texto de boas-vindas do /start (até 800 caracteres). "
                                   "Mande <b>-</b> para voltar ao padrão"),
    "suporte": ("📞 Suporte", "o @ ou link de contato do suporte. Mande <b>-</b> para desligar"),
}


async def pedir_config(update: Update, context: ContextTypes.DEFAULT_TYPE, chave: str) -> None:
    context.user_data["esperando"] = f"cfg:{chave}"
    nome, pedido = CAMPOS[chave]
    atual = cfg(chave)
    extra = None
    if chave == "midia" and atual:
        extra = [B("🚫 Remover mídia", "semmidia")]
    elif chave == "descricao" and ligado("rico"):
        pedido = ("o texto da lista (até 4000 caracteres). O ✨ Texto rico está ligado, então vale:\n"
                  "<code># Título</code>, <code>## Subtítulo</code>, <code>**negrito**</code>, "
                  "<code>*itálico*</code>, <code>==marcado==</code>, <code>> citação</code>, "
                  "<code>- lista</code>, <code>---</code> (linha) e tabelas "
                  "<code>| A | B |</code>. Negrito e itálico do próprio Telegram também valem.")
        if atual:
            pedido += f"\n\nAtual:\n<i>{esc(cfg('descricao_md') or atual)}</i>"
    elif chave in ("descricao", "inicio") and atual:
        pedido += f"\n\nAtual:\n<i>{esc(atual)}</i>"
    elif chave not in ("midia",):
        pedido += f"\n\nAtual: <b>{esc(atual) or '—'}</b>"
    await tela(update, f"{nome}\n\nMande {pedido}", kb(extra, [B("✖️ Cancelar", "adm")]))


def validar_config(chave: str, texto: str) -> tuple[str | None, str]:
    """Devolve (valor_ok, erro)."""
    texto = texto.strip()
    if chave == "horarios":
        hs = set()
        for parte in texto.replace(";", ",").replace(" ", ",").split(","):
            if not parte:
                continue
            try:
                h, m = map(int, parte.split(":"))
                dtime(h, m)
            except ValueError:
                return None, f"\"{parte}\" não é um horário. Use HH:MM, por exemplo 08:00, 20:00."
            hs.add(f"{h:02d}:{m:02d}")
        if not 1 <= len(hs) <= 6:
            return None, "Mande de 1 a 6 horários."
        return ", ".join(sorted(hs)), ""
    if chave == "descricao":
        limite = 4000 if ligado("rico") else 900
        if len(texto) > limite:
            return None, f"Texto com {len(texto)} caracteres. O limite é {limite}."
        return texto, ""
    if chave == "inicio":
        if texto == "-":
            return "", ""
        if len(texto) > 800:
            return None, f"Texto com {len(texto)} caracteres. O limite é 800."
        return texto, ""
    if chave == "suporte":
        if texto == "-":
            return "", ""
        if texto.startswith("@") and len(texto) > 3 and " " not in texto:
            return texto, ""
        if texto.startswith("https://"):
            return texto, ""
        return None, "Mande um @usuario ou um link começando com https://"
    if not texto.isdigit():
        return None, "Mande só um número, por exemplo 30."
    n = int(texto)
    if chave == "maximo" and not 2 <= n <= 90:
        return None, "Os botões por lista precisam ficar entre 2 e 90."
    if chave == "horas_apagar" and not 1 <= n <= 48:
        return None, "Escolha entre 1 e 48 horas."
    return str(n), ""


async def tela_dias(update: Update) -> None:
    d = cfg("dias")
    botoes = [B(f"{'✅' if str(i) in d else '▫️'} {nome}", f"dia:{i}") for i, nome in enumerate(DIAS)]
    await tela(update, f"📅 <b>Dias de postagem</b>\n\nHoje: {texto_dias()}.\nToque para ligar ou desligar:",
               InlineKeyboardMarkup([botoes[:4], botoes[4:], [B("⬅️ Painel", "adm")]]))


# ---------------------------------------------------------------- rodízio de capas e textos

TIPOS = {"photo": "🖼️ Foto", "video": "🎬 Vídeo", "animation": "🎞️ GIF"}


async def tela_capas(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    caps = itens("capas")
    cheio = len(caps) >= MAX_ROD
    if cheio:
        context.user_data.pop("esperando", None)
    else:
        context.user_data["esperando"] = "capa"  # fica ouvindo: dá para mandar várias de uma vez
    modo = cfg("capa_modo")
    fixa = next((i for i, r in enumerate(caps, 1) if str(r["id"]) == cfg("capa_fixa")), 0)
    explica = {"rodizio": "A cada lista nova entra a próxima capa da fila, e depois da última volta para a primeira.",
               "fixa": (f"Toda lista sai com a capa {fixa}." if fixa else
                        "Nenhuma capa fixa escolhida: abra uma capa e toque em 📌 Usar sempre esta."),
               "sorteio": "A cada lista nova o bot sorteia uma das capas."}[modo]
    texto = ("🖼️ <b>Capas da lista</b>\n\n"
             f"Modo: <b>{CAPA_MODOS[modo]}</b>. {explica}\n\n"
             + (f"{len(caps)} de {MAX_ROD} capas. " if caps else "Nenhuma capa: a lista sai só com texto. ")
             + ("Cheio: apague uma para pôr outra." if cheio else
                "👉 Mande aqui fotos, vídeos ou GIFs (pode mandar várias de uma vez)."))
    botoes = [B(f"{i}. {TIPOS.get(r['tipo'], '🖼️')}" + (" 📌" if i == fixa and modo == "fixa" else ""),
                f"capv:{r['id']}") for i, r in enumerate(caps, 1)]
    linhas = [[B(f"Modo: {CAPA_MODOS[modo]} (trocar)", "capmodo")]]
    linhas += [botoes[i:i + 2] for i in range(0, len(botoes), 2)]
    if caps:
        linhas.append([B("🗑️ Apagar todas as capas", "capxall")])
    linhas.append([B("⬅️ Painel", "adm")])
    await tela(update, texto, InlineKeyboardMarkup(linhas))


async def ver_capa(update: Update, context: ContextTypes.DEFAULT_TYPE, capa_id: int) -> None:
    r = db.execute("SELECT * FROM capas WHERE id=?", (capa_id,)).fetchone()
    if not r:
        await tela_capas(update, context)
        return
    enviar = {"video": context.bot.send_video, "animation": context.bot.send_animation}.get(
        r["tipo"], context.bot.send_photo)
    await enviar(update.effective_chat.id, r["file_id"], caption="👆 Uma das capas da lista.",
                 reply_markup=kb([B("📌 Usar sempre esta", f"capfix:{capa_id}")],
                                 [B("🗑️ Apagar esta capa", f"capx:{capa_id}")], [B("⬅️ Capas", "caps")]))


async def tela_textos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("esperando", None)
    txts = itens("textos")
    texto = ("📝 <b>Textos da lista</b>\n\n"
             "A cada lista nova entra o próximo texto da fila, e depois do último volta para o primeiro.\n\n"
             f"{len(txts)} de {MAX_ROD} textos. Toque num texto para ver ou apagar.")
    linhas = [[B(f"{i}. {(r['texto'].strip().splitlines() or ['—'])[0].lstrip('# ')[:40]}", f"txtv:{r['id']}")]
              for i, r in enumerate(txts, 1)]
    if len(txts) < MAX_ROD:
        linhas.append([B("➕ Novo texto", "txtnovo")])
    linhas.append([B("⬅️ Painel", "adm")])
    await tela(update, texto, InlineKeyboardMarkup(linhas))


async def ver_texto(update: Update, context: ContextTypes.DEFAULT_TYPE, texto_id: int) -> None:
    r = db.execute("SELECT * FROM textos WHERE id=?", (texto_id,)).fetchone()
    if not r:
        await tela_textos(update, context)
        return
    await tela(update, f"📝 <b>Texto no rodízio</b>\n\n{esc(r['md'] or r['texto'])}", kb(
        [B("🗑️ Apagar este texto", f"txtx:{texto_id}")], [B("⬅️ Textos", "txts")]))


async def pedir_texto(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["esperando"] = "texto"
    pedido = "o texto (headline) da lista, até 900 caracteres."
    if ligado("rico"):
        pedido = ("o texto (headline) da lista, até 4000 caracteres. O ✨ Texto rico está ligado, então vale:\n"
                  "<code># Título</code>, <code>**negrito**</code>, <code>*itálico*</code>, "
                  "<code>==marcado==</code>, <code>> citação</code>, <code>- lista</code> e tabelas.")
    await tela(update, f"📝 <b>Novo texto</b>\n\nMande {pedido}", kb([B("✖️ Cancelar", "txts")]))


# ---------------------------------------------------------------- links avulsos


async def tela_links(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("esperando", None)
    rows = db.execute("SELECT * FROM links ORDER BY posicao DESC, id").fetchall()
    texto = ("🔗 <b>Meus botões</b>\n\nLinks avulsos que entram em toda lista "
             "(no topo ou no fim). Só você mexe aqui.\n\n"
             + (f"{len(rows)} de {MAX_LINKS} botões." if rows else "Nenhum botão ainda."))
    linhas = [[B(f"{'⬆️' if r['posicao'] == 'topo' else '⬇️'} {r['texto'][:40]}", f"bt:{r['id']}")]
              for r in rows]
    if len(rows) < MAX_LINKS:
        linhas.append([B("➕ Novo botão", "btnovo")])
    linhas.append([B("⬅️ Painel", "adm")])
    await tela(update, texto, InlineKeyboardMarkup(linhas))


async def tela_link(update: Update, link_id: int) -> None:
    r = db.execute("SELECT * FROM links WHERE id=?", (link_id,)).fetchone()
    if not r:
        await tela(update, "Botão não encontrado.", kb([B("⬅️ Meus botões", "bts")]))
        return
    pos = "no topo" if r["posicao"] == "topo" else "no fim"
    await tela(update, f"🔗 <b>{esc(r['texto'])}</b>\n{esc(r['url'])}\n\nAparece {pos} da lista.", kb(
        [U("🔗 Testar link", r["url"])],
        [B("⬆️ Mover para o topo" if r["posicao"] != "topo" else "⬇️ Mover para o fim", f"btpos:{link_id}")],
        [B("🗑️ Apagar botão", f"btdel:{link_id}")],
        [B("⬅️ Meus botões", "bts")],
    ))


def validar_link(texto: str) -> tuple[tuple[str, str] | None, str]:
    if "|" not in texto:
        return None, "Use o formato: Texto do botão | https://link"
    rotulo, url = (p.strip() for p in texto.split("|", 1))
    if not rotulo or len(rotulo) > 60:
        return None, "O texto do botão precisa ter de 1 a 60 caracteres."
    if url.startswith("@"):
        url = f"https://t.me/{url[1:]}"
    if not url.startswith(("https://", "http://", "tg://")):
        return None, "O link precisa começar com https://"
    return (rotulo, url), ""


# ---------------------------------------------------------------- moderação e canais


def tela_pendente_texto(r) -> str:
    return (
        f"⏳ <b>Aguardando aprovação</b>\n\n"
        f"{icone(r)} {esc(r['titulo'])}\n"
        f"👥 {num(r['membros'])} membros\n"
        f"📂 {esc(r['categoria'])}\n"
        f"🔗 {esc(r['link'])}"
    )


def teclado_pendente(chat_id: int) -> InlineKeyboardMarkup:
    return kb([B("✅ Aprovar", f"ap:{chat_id}"), B("❌ Rejeitar", f"rj:{chat_id}")],
              [B("⬅️ Painel", "adm")])


async def pendentes(update: Update) -> None:
    rows = db.execute("SELECT * FROM canais WHERE ativo=1 AND aprovado=0 AND bloqueado=0 "
                      "ORDER BY criado_em").fetchall()
    if not rows:
        await tela(update, "⏳ Nada aguardando aprovação. 🎉", kb([B("⬅️ Painel", "adm")]))
        return
    r = rows[0]
    await tela(update, tela_pendente_texto(r) + f"\n\n<i>{len(rows)} na fila</i>", teclado_pendente(r["chat_id"]))


async def lista_admin(update: Update, tipo: str, pagina: int) -> None:
    filtro = "tipo='channel'" if tipo == "c" else "tipo!='channel'"
    rows = db.execute(f"SELECT * FROM canais WHERE {filtro} "
                      "ORDER BY bloqueado, ativo DESC, membros DESC").fetchall()
    nome = "📢 Canais do bot" if tipo == "c" else "👥 Grupos do bot"
    texto = f"{nome} ({len(rows)})\n\nToque em um para remover ou bloquear:"
    await tela(update, texto, paginar(
        rows, pagina, f"lst:{tipo}", "adm",
        lambda r: f"{status_de(r)[:1]} {rotulo_canal(r)}",
        lambda r: f"ca:{r['chat_id']}",
    ))


async def canal_admin(update: Update, chat_id: int) -> None:
    r = canal(chat_id)
    if not r:
        await tela(update, "Não encontrado.", kb([B("⬅️ Painel", "adm")]))
        return
    volta = "lst:c:0" if r["tipo"] == ChatType.CHANNEL else "lst:g:0"
    await tela(update, ficha(r), kb(
        [U("🔗 Abrir", r["link"])],
        [B("🗑️ Remover da lista", f"rm:{chat_id}")] if r["ativo"] else None,
        [B("✅ Desbloquear", f"dbl:{chat_id}") if r["bloqueado"] else B("⛔ Bloquear", f"bl:{chat_id}")],
        [B("📂 Mudar categoria", f"setcat:{chat_id}")],
        [B("⬅️ Voltar", volta)],
    ))


async def verificar(bot) -> str:
    rows = db.execute("SELECT * FROM canais WHERE ativo=1").fetchall()
    nomes, links, saiu = 0, 0, []
    for r in rows:
        try:
            chat = await bot.get_chat(r["chat_id"])
            eu = await bot.get_chat_member(r["chat_id"], bot.id)
            membros = await bot.get_chat_member_count(r["chat_id"])
        except TelegramError:
            eu = None
        if eu is None or eu.status != ChatMemberStatus.ADMINISTRATOR:
            db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (r["chat_id"],))
            saiu.append(r["titulo"])
            continue
        link = await link_do_canal(bot, r["chat_id"]) or r["link"]
        nomes += chat.title != r["titulo"]
        links += link != r["link"]
        db.execute("UPDATE canais SET titulo=?, link=?, membros=? WHERE chat_id=?",
                   (chat.title, link, membros, r["chat_id"]))
        await asyncio.sleep(0.05)
    db.commit()
    texto = (f"🔄 <b>Verificação concluída</b>\n\n"
             f"Conferidos: {len(rows)}\nNomes atualizados: {nomes}\nLinks atualizados: {links}\n"
             f"Saíram da lista (não sou mais admin): {len(saiu)}")
    if saiu:
        texto += "\n" + esc(", ".join(saiu[:20]))
    return texto


async def estatisticas(update: Update) -> None:
    total, membros = db.execute(
        f"SELECT COUNT(*), COALESCE(SUM(membros),0) FROM canais WHERE {NA_LISTA}").fetchone()
    por_cat = db.execute(
        f"SELECT categoria, COUNT(*) n FROM canais WHERE {NA_LISTA} GROUP BY categoria ORDER BY n DESC"
    ).fetchall()
    maior = db.execute(f"SELECT titulo, membros FROM canais WHERE {NA_LISTA} "
                       "ORDER BY membros DESC LIMIT 1").fetchone()
    no_ar = contar("SELECT COUNT(*) FROM envios")
    texto = (
        "📊 <b>Estatísticas</b>\n\n"
        f"👤 Usuários do bot: <b>{contar('SELECT COUNT(*) FROM usuarios')}</b>\n"
        f"✅ Na lista: <b>{total}</b>\n"
        f"⏳ Pendentes: <b>{contar('SELECT COUNT(*) FROM canais WHERE ativo=1 AND aprovado=0 AND bloqueado=0')}</b>\n"
        f"⏸️ Fora da lista: <b>{contar('SELECT COUNT(*) FROM canais WHERE ativo=0 AND bloqueado=0')}</b>\n"
        f"⛔ Bloqueados: <b>{contar('SELECT COUNT(*) FROM canais WHERE bloqueado=1')}</b>\n"
        f"👥 Membros somados: <b>{num(membros)}</b>\n"
        f"📬 Listas no ar agora: <b>{no_ar}</b>\n"
    )
    if maior:
        texto += f"🏆 Maior: {esc(maior['titulo'])} ({num(maior['membros'])})\n"
    if por_cat:
        texto += "\n<b>Por categoria:</b>\n" + "\n".join(f"{esc(c)}: {n}" for c, n in por_cat)
    await tela(update, texto, kb([B("⬅️ Painel", "adm")]))


async def exportar(update: Update) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["user_id", "nome", "username", "desde"])
    for r in db.execute("SELECT * FROM usuarios ORDER BY criado_em"):
        w.writerow([r["user_id"], r["nome"], f"@{r['username']}" if r["username"] else "", r["criado_em"][:10]])
    dados = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    await update.effective_chat.send_document(dados, filename=f"usuarios-{agora():%Y-%m-%d}.csv",
                                              caption="📄 Usuários do bot")


async def enviar_anuncio(bot, de_chat: int, msg_id: int) -> str:
    ids = [r[0] for r in db.execute("SELECT user_id FROM usuarios")]
    ok = 0
    for uid in ids:
        try:
            await bot.copy_message(uid, de_chat, msg_id)
            ok += 1
        except TelegramError:
            pass  # bloqueou o bot
        await asyncio.sleep(0.05)
    return f"📣 Anúncio entregue para <b>{ok}</b> de {len(ids)} usuários."


# ================================================================ roteador de botões


async def botoes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    dado = q.data or ""
    cmd, _, resto = dado.partition(":")
    args = resto.split(":") if resto else []
    bot = context.bot
    try:
        await q.answer()
    except TelegramError:
        pass

    # ----- telas públicas
    if cmd == "nada":
        return
    if cmd == "menu":
        await menu(update, context)
    elif cmd == "ajuda":
        await ajuda(update, context)
    elif cmd == "cats":
        await categorias(update, context)
    elif cmd == "cat":
        await lista_categoria(update, context, int(args[0]), int(args[1]))
    elif cmd == "lang":
        await tela_idioma(update)
    elif cmd == "setlang" and args and args[0] in IDIOMAS:
        u = update.effective_user
        db.execute("INSERT OR IGNORE INTO usuarios (user_id, nome, username, criado_em) VALUES (?,?,?,?)",
                   (u.id, u.full_name, u.username, agora().isoformat()))
        db.execute("UPDATE usuarios SET idioma=? WHERE user_id=?", (args[0], u.id))
        db.commit()
        await menu(update, context)
    elif cmd == "pop":
        await populares(update, int(args[0]))
    elif cmd == "rec":
        await recentes(update, int(args[0]))
    elif cmd == "busca":
        await pedir_busca(update, context)
    elif cmd == "meus":
        await meus_canais(update, context)
    elif cmd == "meu":
        await meu_canal(update, int(args[0]))

    # ----- ações do dono do canal
    elif cmd in ("setcat", "pc", "sair", "sairok", "volta"):
        chat_id = int(args[0])
        r = canal(chat_id)
        lg = L(update)
        if not dono_ou_admin(update, r):
            await tela(update, T(lg, "so_dono"), kb([B(T(lg, "inicio"), "menu")]))
        elif cmd == "setcat":
            await tela(update, T(lg, "cat_de", t=esc(r["titulo"])), teclado_categorias(chat_id, lg))
        elif cmd == "pc":
            c = cat_por_id(int(args[1]))
            if c:
                db.execute("UPDATE canais SET categoria=? WHERE chat_id=?", (c["nome"], chat_id))
                db.commit()
            await meu_canal(update, chat_id)
        elif cmd == "sair":
            await tela(update, T(lg, "sair_conf", t=esc(r["titulo"])),
                       kb([B(T(lg, "b_sim_remover"), f"sairok:{chat_id}")],
                          [B(T(lg, "b_nao_voltar"), f"meu:{chat_id}")]))
        elif cmd == "sairok":
            await remover_pelo_dono(bot, r)
            await tela(update, T(lg, "removido", t=esc(r["titulo"])),
                       kb([B(T(lg, "b_meus"), "meus"), B(T(lg, "inicio"), "menu")]))
        elif cmd == "volta":
            ok, msg = await registrar(bot, chat_id, r["dono_id"])
            if ok:
                await meu_canal(update, chat_id)
            else:
                await tela(update, msg, kb([B(T(lg, "voltar"), f"meu:{chat_id}")]))

    # ----- daqui para baixo, só o dono do bot
    elif not eh_admin(update):
        lg = L(update)
        await tela(update, T(lg, "area_dono"), kb([B(T(lg, "inicio"), "menu")]))

    # categorias (criar, renomear, excluir)
    elif cmd == "catadm":
        await tela_cats_admin(update, context)
    elif cmd == "autocat":
        if args and args[0] == "ok":
            mud = context.user_data.pop("auto_cat", None) or {}
            nomes = {c["nome"] for c in cats()}
            for chat_id, nome in mud.items():
                if nome in nomes:
                    db.execute("UPDATE canais SET categoria=? WHERE chat_id=?", (nome, chat_id))
            db.commit()
            await update.effective_chat.send_message(f"🪄 Pronto: {len(mud)} canais organizados.")
            await tela_cats_admin(update, context)
        else:
            await tela_auto_cat(update, context)
    elif cmd == "catv":
        await tela_cat_admin(update, context, int(args[0]))
    elif cmd in ("catn", "cate"):
        context.user_data["esperando"] = "catn" if cmd == "catn" else f"cate:{args[0]}"
        await tela(update, "📂 <b>Nome da categoria</b>\n\nMande o nome em português. Se quiser, mande também "
                           "em inglês e espanhol, separados por <b>|</b>:\n\n"
                           "<code>🎓 Cursos | 🎓 Courses | 🎓 Cursos</code>\n\n"
                           "Sem a tradução, quem usa em inglês ou espanhol vê o nome em português.",
                   kb([B("✖️ Cancelar", "catadm" if cmd == "catn" else f"catv:{args[0]}")]))
    elif cmd == "catx":
        c = cat_por_id(int(args[0]))
        destino = destino_exclusao(c) if c else None
        if not c or not destino:
            await tela(update, "⚠️ Precisa sobrar pelo menos uma categoria.", kb([B("⬅️ Categorias", "catadm")]))
        else:
            n = contar("SELECT COUNT(*) FROM canais WHERE categoria=?", c["nome"])
            await tela(update, f"🗑️ <b>Excluir {esc(c['nome'])}?</b>\n\n"
                               f"Os {n} canais dela vão para <b>{esc(destino)}</b>.",
                       kb([B("✅ Sim, excluir", f"catxok:{c['id']}")], [B("⬅️ Não", f"catv:{c['id']}")]))
    elif cmd == "catxok":
        c = cat_por_id(int(args[0]))
        destino = destino_exclusao(c) if c else None
        if c and destino:
            db.execute("UPDATE canais SET categoria=? WHERE categoria=?", (destino, c["nome"]))
            db.execute("DELETE FROM categorias WHERE id=?", (c["id"],))
            db.commit()
        await tela_cats_admin(update, context)
    elif cmd == "adm":
        await painel(update, context)
    elif cmd == "cfg":
        await pedir_config(update, context, args[0])
    elif cmd == "tg":
        set_cfg(args[0], "0" if ligado(args[0]) else "1")
        await painel(update, context)
    elif cmd == "cy":
        opcoes = {"aceita": list(ACEITA), "colunas": list(LAYOUTS), "ordem": list(ORDEM),
                  "cores": list(CORES), "impulsos": ["0", "1", "3", "5", "10"]}[args[0]]
        atual = cfg(args[0])
        set_cfg(args[0], opcoes[(opcoes.index(atual) + 1) % len(opcoes)])
        await painel(update, context)
    elif cmd == "cores":
        await tela_cores(update)
    elif cmd == "corset":
        if args[0] in CORES:
            set_cfg("cores", args[0])
        await tela_cores(update)
    elif cmd == "semmidia":
        set_cfg("midia", "")
        set_cfg("midia_tipo", "")
        await painel(update, context)
    elif cmd == "dias":
        await tela_dias(update)
    elif cmd == "dia":
        d = set(cfg("dias")) ^ {args[0]}
        if d:
            set_cfg("dias", "".join(sorted(d)))
            agendar(context.application)
        await tela_dias(update)

    # rodízio de capas e textos
    elif cmd == "caps":
        await tela_capas(update, context)
    elif cmd == "capv":
        await ver_capa(update, context, int(args[0]))
    elif cmd == "capmodo":
        modos = list(CAPA_MODOS)
        set_cfg("capa_modo", modos[(modos.index(cfg("capa_modo")) + 1) % len(modos)])
        await tela_capas(update, context)
    elif cmd == "capfix":
        set_cfg("capa_fixa", args[0])
        set_cfg("capa_modo", "fixa")
        await update.effective_chat.send_message("📌 Pronto: toda lista sai com esta capa.")
        await tela_capas(update, context)
    elif cmd == "capx":
        db.execute("DELETE FROM capas WHERE id=?", (int(args[0]),))
        db.commit()
        aplicar_giro()
        try:
            await update.callback_query.message.delete()
        except TelegramError:
            pass
        await update.effective_chat.send_message("🗑️ Capa apagada.")
        await tela_capas(update, context)
    elif cmd == "capxall":
        if args and args[0] == "ok":
            db.execute("DELETE FROM capas")
            db.commit()
            set_cfg("capa_fixa", "")
            aplicar_giro()
            await update.effective_chat.send_message("🗑️ Todas as capas foram apagadas.")
            await tela_capas(update, context)
        else:
            n = len(itens("capas"))
            await tela(update, f"🗑️ <b>Apagar as {n} capas?</b>\n\nNão dá para desfazer. "
                               "Sem capa, a lista sai só com texto até você mandar outras.",
                       kb([B("✅ Sim, apagar todas", "capxall:ok")], [B("⬅️ Não, voltar", "caps")]))
    elif cmd == "txts":
        await tela_textos(update, context)
    elif cmd == "txtv":
        await ver_texto(update, context, int(args[0]))
    elif cmd == "txtnovo":
        if len(itens("textos")) >= MAX_ROD:
            await tela_textos(update, context)
        else:
            await pedir_texto(update, context)
    elif cmd == "txtx":
        if len(itens("textos")) <= 1:
            await tela(update, "⚠️ Precisa ficar pelo menos 1 texto. Crie outro antes de apagar este.",
                       kb([B("⬅️ Textos", "txts")]))
        else:
            db.execute("DELETE FROM textos WHERE id=?", (int(args[0]),))
            db.commit()
            aplicar_giro()
            await tela_textos(update, context)

    # editar botões da lista
    elif cmd == "ed":
        await tela_editar_botoes(update, context)
    elif cmd == "edb":
        await tela_editar_botao(update, context, resto)
    elif cmd == "edn":
        context.user_data["esperando"] = f"edn:{resto}"
        atual = (ajustes_botoes().get(resto) or {}).get("rotulo") or original_botao(resto) or ""
        await tela(update, "✏️ <b>Novo nome do botão</b>\n\n"
                           f"Nome atual: <code>{esc(atual)}</code> (toque para copiar)\n\n"
                           "Mande o texto. Para um emoji animado, "
                           "comece com ele (ex.: 🔥 Free Kindle Books): o primeiro emoji animado "
                           "vira o ícone do botão.",
                   kb([B("✖️ Cancelar", f"edb:{resto}")]))
    elif cmd == "edc":
        ordem = list(CORES_BOTAO)
        atual = (ajustes_botoes().get(resto) or {}).get("cor") or ""
        salvar_ajuste(resto, cor=ordem[(ordem.index(atual) + 1) % len(ordem)] or None)
        await tela_editar_botao(update, context, resto)
    elif cmd == "ede":
        salvar_ajuste(resto, emoji_id=None)
        await tela_editar_botao(update, context, resto)
    elif cmd == "edl":
        context.user_data["esperando"] = f"edl:{resto}"
        await tela(update, "🔗 <b>Link do botão</b>\n\nMande o link (https://...).",
                   kb([B("✖️ Cancelar", f"edb:{resto}")]))
    elif cmd == "edr":
        db.execute("DELETE FROM botoes WHERE chave=?", (resto,))
        db.commit()
        await tela_editar_botao(update, context, resto)

    # links avulsos
    elif cmd == "bts":
        await tela_links(update, context)
    elif cmd == "btnovo":
        context.user_data["esperando"] = "link"
        await tela(update, "🔗 <b>Novo botão</b>\n\nMande assim:\n"
                           "<code>Texto do botão | https://link</code>\n\n"
                           "Exemplo: <code>🏠 Apartamentos em Manaus | https://t.me/meucanal</code>",
                   kb([B("✖️ Cancelar", "bts")]))
    elif cmd == "bt":
        await tela_link(update, int(args[0]))
    elif cmd == "btpos":
        db.execute("UPDATE links SET posicao=CASE posicao WHEN 'topo' THEN 'fim' ELSE 'topo' END WHERE id=?",
                   (int(args[0]),))
        db.commit()
        await tela_link(update, int(args[0]))
    elif cmd == "btdel":
        db.execute("DELETE FROM links WHERE id=?", (int(args[0]),))
        db.commit()
        await tela_links(update, context)

    # moderação e canais
    elif cmd == "pend":
        await pendentes(update)
    elif cmd in ("ap", "rj"):
        chat_id = int(args[0])
        r = canal(chat_id)
        if r:
            if cmd == "ap":
                db.execute("UPDATE canais SET aprovado=1 WHERE chat_id=?", (chat_id,))
                await avisar(bot, r["dono_id"], T(lang_de(r["dono_id"]), "aprovado", t=esc(r["titulo"])))
            else:
                db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (chat_id,))
                await avisar(bot, r["dono_id"], T(lang_de(r["dono_id"]), "reprovado", t=esc(r["titulo"])))
            db.commit()
        await pendentes(update)
    elif cmd == "lst":
        await lista_admin(update, args[0], int(args[1]))
    elif cmd == "ca":
        await canal_admin(update, int(args[0]))
    elif cmd in ("rm", "bl", "dbl"):
        chat_id = int(args[0])
        sql = {"rm": "ativo=0", "bl": "bloqueado=1, ativo=0", "dbl": "bloqueado=0, ativo=1"}[cmd]
        db.execute(f"UPDATE canais SET {sql} WHERE chat_id=?", (chat_id,))
        db.commit()
        await canal_admin(update, chat_id)
    elif cmd == "verif":
        await tela(update, "🔄 Verificando canais e grupos...")
        await tela(update, await verificar(bot), kb([B("⬅️ Painel", "adm")]))
    elif cmd == "stats":
        await estatisticas(update)

    # lista
    elif cmd == "pub":
        n = min(contar(f"SELECT COUNT(*) FROM canais WHERE {NA_LISTA}"), int(cfg("maximo")))
        await tela(update, f"📤 Publicar a lista agora em até <b>{n}</b> canais/grupos?\n\n"
                           "As listas que estão no ar serão apagadas antes.",
                   kb([B("✅ Publicar agora", "pubok"), B("✖️ Cancelar", "adm")]))
    elif cmd == "pubok":
        await tela(update, "⏳ Publicando a lista...")
        await tela(update, await fazer_envio(bot), kb([B("⬅️ Painel", "adm")]))
    elif cmd == "previa":
        await previa(update, context)
    elif cmd == "limp":
        await tela(update, f"🧹 Apagar as {contar('SELECT COUNT(*) FROM envios')} listas que estão no ar?",
                   kb([B("✅ Apagar", "limpok"), B("✖️ Cancelar", "adm")]))
    elif cmd == "limpok":
        n = await apagar_envios(bot, tudo=True)
        await tela(update, f"🧹 {n} listas apagadas.", kb([B("⬅️ Painel", "adm")]))

    # usuários
    elif cmd == "anun":
        context.user_data["esperando"] = "anuncio"
        await tela(update, f"📣 <b>Enviar anúncio</b>\n\nMande a mensagem (texto, foto, vídeo...) "
                           f"que vai para os {contar('SELECT COUNT(*) FROM usuarios')} usuários do bot. "
                           "Antes de enviar, eu peço confirmação.",
                   kb([B("✖️ Cancelar", "adm")]))
    elif cmd == "anok":
        rasc = context.user_data.pop("anuncio", None)
        if rasc:
            await tela(update, "⏳ Enviando o anúncio...")
            await tela(update, await enviar_anuncio(bot, *rasc), kb([B("⬅️ Painel", "adm")]))
        else:
            await painel(update, context)
    elif cmd == "exp":
        await exportar(update)


# ================================================================ mensagens no privado


async def mensagem_privada(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Texto ou mídia no privado: responde ao que o bot estava esperando."""
    esperando = context.user_data.get("esperando")
    msg = update.message
    texto = msg.text or ""

    if texto.strip() in {t for t in TXT["b_menu"]}:  # botão fixo Menu: sempre abre o menu, cancela o que esperava
        context.user_data["tecl"] = True
        await menu(update, context)
        return
    if esperando == "busca" and texto:
        context.user_data.pop("esperando")
        await resultado_busca(update, texto.strip()[:50])
        return
    if not eh_admin(update) or not esperando:
        await por_teclado_menu(update, context)
        await menu(update, context)
        return

    if esperando == "anuncio":
        context.user_data.pop("esperando")
        context.user_data["anuncio"] = (msg.chat_id, msg.message_id)
        n = contar("SELECT COUNT(*) FROM usuarios")
        await msg.reply_text(f"👆 Enviar este anúncio para {n} usuários?",
                             reply_markup=kb([B("✅ Enviar", "anok"), B("✖️ Cancelar", "adm")]))
    elif esperando.startswith("edn:"):
        ch = esperando[4:]
        emoji_id, rotulo = None, texto
        for ent in msg.entities or []:
            if ent.type == MessageEntity.CUSTOM_EMOJI:
                emoji_id = ent.custom_emoji_id
                rotulo = rotulo.replace(msg.parse_entity(ent), "", 1)
                break
        rotulo = " ".join(rotulo.split())[:64]
        if not rotulo and not emoji_id:
            await msg.reply_text("Mande o texto do botão, ou toque em Cancelar.")
            return
        context.user_data.pop("esperando")
        campos = {"rotulo": rotulo} if rotulo else {}
        if emoji_id:
            campos["emoji_id"] = emoji_id
        salvar_ajuste(ch, **campos)
        await tela_editar_botao(update, context, ch)
    elif esperando == "catn" or esperando.startswith("cate:"):
        partes = [" ".join(x.split())[:40] for x in texto.split("|")]
        nome = partes[0] if partes else ""
        if not nome:
            await msg.reply_text("Mande o nome da categoria, ou toque em Cancelar.")
            return
        en = partes[1] if len(partes) > 1 and partes[1] else None
        es = partes[2] if len(partes) > 2 and partes[2] else None
        velha = cat_por_id(int(esperando[5:])) if esperando.startswith("cate:") else None
        outra = db.execute("SELECT id FROM categorias WHERE nome=?", (nome,)).fetchone()
        if outra and (not velha or outra[0] != velha["id"]):
            await msg.reply_text("❌ Já existe uma categoria com esse nome. Mande outro:")
            return
        context.user_data.pop("esperando")
        if velha:
            db.execute("UPDATE categorias SET nome=?, en=?, es=? WHERE id=?", (nome, en, es, velha["id"]))
            db.execute("UPDATE canais SET categoria=? WHERE categoria=?", (nome, velha["nome"]))
            db.commit()
            await tela_cat_admin(update, context, velha["id"])
        else:
            db.execute("INSERT INTO categorias (id, nome, en, es) VALUES "
                       "((SELECT COALESCE(MAX(id), -1) + 1 FROM categorias),?,?,?)", (nome, en, es))
            db.commit()
            await msg.reply_text(f"✅ Categoria {nome} criada.")
            await tela_cats_admin(update, context)
    elif esperando.startswith("edl:"):
        url = texto.strip()
        if not re.match(r"https?://\S+$", url):
            await msg.reply_text("❌ Mande um link começando com https://")
            return
        context.user_data.pop("esperando")
        salvar_ajuste(esperando[4:], url=url)
        await tela_editar_botao(update, context, esperando[4:])
    elif esperando == "link":
        valor, erro = validar_link(texto)
        if erro:
            await msg.reply_text(f"❌ {erro}")
            return
        context.user_data.pop("esperando")
        db.execute("INSERT INTO links (texto, url) VALUES (?,?)", valor)
        db.commit()
        await msg.reply_text("✅ Botão criado. Ele entra no fim de toda lista.")
        await tela_links(update, context)
    elif esperando == "capa":
        if msg.photo:
            fid, tipo = msg.photo[-1].file_id, "photo"
        elif msg.video:
            fid, tipo = msg.video.file_id, "video"
        elif msg.animation:
            fid, tipo = msg.animation.file_id, "animation"
        else:
            await msg.reply_text("Mande uma foto, vídeo ou GIF, ou toque em Painel.")
            return
        n = len(itens("capas"))
        if n >= MAX_ROD:
            context.user_data.pop("esperando", None)
            await msg.reply_text(f"⚠️ Já tem {MAX_ROD} capas. Apague uma para pôr outra.",
                                 reply_markup=kb([B("🖼️ Capas", "caps")]))
            return
        db.execute("INSERT INTO capas (file_id, tipo) VALUES (?,?)", (fid, tipo))
        db.commit()
        if n + 1 >= MAX_ROD:
            context.user_data.pop("esperando", None)
        await msg.reply_text(f"✅ Capa {n + 1} de {MAX_ROD} salva.",
                             reply_markup=kb([B("🖼️ Ver capas", "caps"), B("⬅️ Painel", "adm")]))
    elif esperando == "texto":
        if not texto:
            await msg.reply_text("Mande em texto, ou toque em Cancelar.")
            return
        valor, erro = validar_config("descricao", texto)
        if erro:
            await msg.reply_text(f"❌ {erro} Tente de novo:")
            return
        context.user_data.pop("esperando")
        if len(itens("textos")) >= MAX_ROD:
            await msg.reply_text(f"⚠️ Já tem {MAX_ROD} textos. Apague um para pôr outro.")
            await tela_textos(update, context)
            return
        md = arrumar_md((msg.text_html or valor).replace("&gt;", ">").strip())
        db.execute("INSERT INTO textos (texto, md) VALUES (?,?)", (valor, md))
        db.commit()
        if not ligado("rico") and parece_md(md):
            set_cfg("rico", "1")
            await msg.reply_text("✨ Vi formatação ou emoji animado no texto e liguei o Texto rico.")
        await msg.reply_text(f"✅ Texto {len(itens('textos'))} de {MAX_ROD} salvo.")
        await tela_textos(update, context)
    elif esperando == "cfg:midia":
        if msg.photo:
            fid, tipo = msg.photo[-1].file_id, "photo"
        elif msg.video:
            fid, tipo = msg.video.file_id, "video"
        elif msg.animation:
            fid, tipo = msg.animation.file_id, "animation"
        else:
            await msg.reply_text("Mande uma foto, vídeo ou GIF, ou toque em Cancelar.")
            return
        context.user_data.pop("esperando")
        set_cfg("midia", fid)
        set_cfg("midia_tipo", tipo)
        await msg.reply_text("✅ Mídia da lista salva.")
        await painel(update, context)
    elif esperando.startswith("cfg:"):
        chave = esperando[4:]
        if not texto:
            await msg.reply_text("Mande em texto, ou toque em Cancelar.")
            return
        valor, erro = validar_config(chave, texto)
        if erro:
            await msg.reply_text(f"❌ {erro} Tente de novo:")
            return
        context.user_data.pop("esperando")
        set_cfg(chave, valor)
        if chave == "descricao":
            # versão para o texto rico: mantém negrito/itálico/links do Telegram como HTML
            md = arrumar_md((msg.text_html or valor).replace("&gt;", ">").strip())
            set_cfg("descricao_md", md)
            if not ligado("rico") and parece_md(md):
                set_cfg("rico", "1")
                await msg.reply_text("✨ Vi formatação ou emoji animado no texto e liguei o Texto rico.")
        if chave == "horarios":
            agendar(context.application)
        await msg.reply_text(f"✅ {CAMPOS[chave][0]} salvo.")
        await painel(update, context)
    else:
        await menu(update, context)


# ================================================================ comandos


def teclado_menu(lg: str) -> ReplyKeyboardMarkup:
    """Botão fixo embaixo do campo de texto: traz o menu de volta quando a conversa sobe."""
    return ReplyKeyboardMarkup([[KeyboardButton(T(lg, "b_menu"), style="success")]],
                               resize_keyboard=True, is_persistent=True)


async def por_teclado_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, sempre: bool = False) -> None:
    if context.user_data.get("tecl") and not sempre:
        return
    lg = L(update)
    try:
        await update.effective_chat.send_message(T(lg, "tecl_ok"), reply_markup=teclado_menu(lg),
                                                 parse_mode=ParseMode.HTML)
        context.user_data["tecl"] = True
    except TelegramError:
        pass


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.info("/start de %s (%s)", update.effective_user.first_name, update.effective_user.id)
    await por_teclado_menu(update, context, sempre=True)
    await menu(update, context)


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if eh_admin(update):
        await painel(update, context)


async def cmd_publicar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if eh_admin(update):
        await update.message.reply_text("⏳ Publicando a lista...")
        await update.message.reply_text(await fazer_envio(context.bot), parse_mode=ParseMode.HTML)


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lg = L(update)
    if not context.args:
        await update.message.reply_text(T(lg, "add_uso"))
        return
    user = update.effective_user
    try:
        chat = await context.bot.get_chat(context.args[0])
        membro = await context.bot.get_chat_member(chat.id, user.id)
    except TelegramError as e:
        await update.message.reply_text(T(lg, "add_naoachei", e=e.message))
        return
    if membro.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER) and not eh_admin(update):
        await update.message.reply_text(T(lg, "add_soadmin"))
        return
    ok, msg = await registrar(context.bot, chat.id, user.id)
    await pos_registro(context.bot, chat.id, user.id, ok, msg)


async def cmd_buscar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args:
        await resultado_busca(update, " ".join(context.args)[:50])
    else:
        await pedir_busca(update, context)


# ================================================================ modo inline


# ---------------------------------------------------------------- busca global
# Usa uma conta comum do Telegram (Telethon) só para pesquisar canais e grupos
# públicos, como a busca global do app. Liga sozinha quando existe busca.session.
cliente_busca = None
cache_busca: dict[str, tuple[datetime, list]] = {}


async def ligar_busca() -> None:
    global cliente_busca
    if not (API_ID and API_HASH and SESSAO_BUSCA.with_suffix(".session").exists()):
        log.info("Busca global desligada (rode login_busca.py para ligar).")
        return
    try:
        from telethon import TelegramClient
        c = TelegramClient(str(SESSAO_BUSCA), API_ID, API_HASH)
        await c.connect()
        if await c.is_user_authorized():
            cliente_busca = c
            log.info("Busca global ligada.")
        else:
            log.warning("Sessão da busca expirou. Rode login_busca.py de novo.")
            await c.disconnect()
    except Exception as e:  # nunca derruba o bot
        log.warning("Busca global não ligou: %s", e)


def username_do_link(link: str | None) -> str | None:
    if link and link.startswith("https://t.me/") and "+" not in link and "joinchat" not in link:
        return link.rsplit("/", 1)[-1] or None
    return None


def foto(username: str | None) -> str | None:
    return f"https://t.me/i/userpic/320/{username}.jpg" if username else None


async def buscar_global(termo: str) -> list[dict]:
    """Canais e grupos públicos do Telegram inteiro. Guarda 30 min por termo."""
    if not cliente_busca or len(termo) < 3:
        return []
    chave = termo.lower()
    if chave in cache_busca and agora() - cache_busca[chave][0] < timedelta(minutes=30):
        return cache_busca[chave][1]
    from telethon import functions
    from telethon.errors import FloodWaitError
    try:
        res = await cliente_busca(functions.contacts.SearchRequest(q=termo, limit=40))
    except FloodWaitError as e:
        log.warning("Busca global em pausa por %ss (limite do Telegram).", e.seconds)
        return []
    except Exception as e:
        log.warning("Busca global falhou: %s", e)
        return []
    achados = []
    for ch in res.chats:
        if not getattr(ch, "username", None) or not getattr(ch, "title", None):
            continue
        achados.append({"id": ch.id, "titulo": ch.title, "username": ch.username,
                        "membros": getattr(ch, "participants_count", None),
                        "canal": bool(getattr(ch, "broadcast", False))})
    if len(cache_busca) > 500:
        cache_busca.clear()
    cache_busca[chave] = (agora(), achados)
    return achados


def resultado_inline(rid: str, titulo: str, username: str | None, link: str,
                     membros, canal_: bool, extra: str = "",
                     capa: str | None = None, lg: str = "pt") -> InlineQueryResultArticle:
    quem = T(lg, "inscritos" if canal_ else "membros")
    qtd = f"[{num(membros)} {quem}]" if membros else ""
    desc = " ".join(x for x in (f"@{username}" if username else "", qtd, extra) if x)
    return InlineQueryResultArticle(
        id=rid,
        title=titulo,
        description=desc,
        thumbnail_url=capa or foto(username),
        input_message_content=InputTextMessageContent(
            f"{'📢' if canal_ else '👥'} <b>{esc(titulo)}</b>\n{esc(desc)}\n{link}",
            parse_mode=ParseMode.HTML,
        ),
        reply_markup=kb([U(T(lg, "b_entrar"), link)]),
    )


def sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", (t or "").lower())
                   if unicodedata.category(c) != "Mn")


def buscar_cadastrados(termo: str, limite: int = 50) -> list:
    """Canais da lista que têm TODAS as palavras-chave no nome, categoria, @ ou assunto (#tags)."""
    palavras = sem_acento(termo).replace("#", " ").replace("@", " ").split()
    achados = []
    for r in db.execute(f"SELECT * FROM canais WHERE {NA_LISTA} ORDER BY membros DESC").fetchall():
        base = sem_acento(" ".join((r["titulo"] or "", r["categoria"] or "", nome_cat(r["categoria"], "en"),
                                    nome_cat(r["categoria"], "es"), r["link"] or "",
                                    tags_canal(r["titulo"] or "", maximo=20))))
        if all(re.search(r"(?<!\w)" + re.escape(p), base) for p in palavras):  # início de palavra
            achados.append(r)
    return achados[:limite]


async def inline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    termo = update.inline_query.query.strip()[:64]
    quem = update.inline_query.from_user
    lg = lang_de(quem.id, quem.language_code)
    rows = buscar_cadastrados(termo)
    resultados, vistos = [], set()
    for r in rows:  # os da lista vêm primeiro, com ⭐
        u = username_do_link(r["link"])
        vistos.add((u or "").lower())
        resultados.append(resultado_inline(f"l{r['chat_id']}", r["titulo"], u, r["link"],
                                           r["membros"], r["tipo"] == ChatType.CHANNEL, "⭐",
                                           WEB_URL + FOTOS[r["chat_id"]] if r["chat_id"] in FOTOS else None, lg))
    for g in await buscar_global(termo):
        if g["username"].lower() in vistos or len(resultados) >= 50:
            continue
        vistos.add(g["username"].lower())
        resultados.append(resultado_inline(f"g{g['id']}", g["titulo"], g["username"],
                                           f"https://t.me/{g['username']}", g["membros"], g["canal"], lg=lg))
    rotulo = T(lg, "inline_busca", t=termo) if termo else T(lg, "inline_lista")
    await update.inline_query.answer(resultados[:50], cache_time=300,
                                     button=InlineQueryResultsButton(rotulo[:64], start_parameter="lista"))


# ================================================================ montagem e envio da lista


def montar_teclado(bot, escolhidos) -> InlineKeyboardMarkup:
    """Lista na arrumação escolhida (colunas ou 1·4·1 / 1·2·1) + links avulsos + botões fixos."""
    larguras = PADRAO_LINHAS.get(cfg("colunas"), [1])
    corte = {1: 60, 2: 28, 3: 18}
    links = db.execute("SELECT * FROM links ORDER BY id").fetchall()
    # links avulsos entram na mesma grade, no mesmo número de colunas
    aj = ajustes_botoes()
    itens_ = ([(f"l{l['id']}", l["texto"], l["url"]) for l in links if l["posicao"] == "topo"]
              + [(f"c{c['chat_id']}", c["titulo"], c["link"]) for c in escolhidos]
              + [(f"l{l['id']}", l["texto"], l["url"]) for l in links if l["posicao"] != "topo"])
    grade, chaves, i, k = [], [], 0, 0
    while i < len(itens_):
        w = larguras[k % len(larguras)]
        bloco = itens_[i:i + w]
        grade.append([U(((aj.get(ch) or {}).get("rotulo") or t)[:corte[w]], u) for ch, t, u in bloco])
        chaves.append([ch for ch, _, _ in bloco])
        i, k = i + w, k + 1
    rodape = [U(rotulo_fixo("add", aj), f"https://t.me/{bot.username}?start=lista")]
    chaves_rod = ["add"]
    if ligado("ver_mais"):
        rodape.append(U(rotulo_fixo("mais", aj), (aj.get("mais") or {}).get("url") or WEB_URL))
        chaves_rod.append("mais")
    pintar(grade, rodape)
    for linha, chs in zip(grade + [rodape], chaves + [chaves_rod]):
        for j, ch in enumerate(chs):
            a = aj.get(ch)
            if a and (a["cor"] or a["emoji_id"]):
                b = linha[j]
                cor = b.style if not a["cor"] else (None if a["cor"] == "none" else a["cor"])
                linha[j] = InlineKeyboardButton(b.text, url=b.url, style=cor,
                                                icon_custom_emoji_id=a["emoji_id"] or None)
    return InlineKeyboardMarkup(grade + [rodape])


# Organizar automaticamente: assunto (pedaço do nome da categoria) -> palavras do nome/descrição do canal.
# A categoria entra pelo nome que o dono deu, então funciona com categorias renomeadas ou criadas.
ASSUNTOS_CAT = [
    (("notic", "news", "jornal"), ("noticia", "news", "jornal", "urgente", "politica", "manchete")),
    (("humor", "meme", "piada"), ("humor", "meme", "piada", "engracad", "zoeira", "risada", "comedia")),
    (("filme", "serie", "cinema"), ("filme", "serie", "cinema", "netflix", "anime", "dorama", "novela")),
    (("music",), ("musica", "music", "playlist", "rap", "funk", "sertanejo", "hits", "cancao")),
    (("esporte", "futebol"), ("futebol", "esporte", "gol", "fc", "nba", "ufc", "flamengo", "corinthians", "palmeiras")),
    (("educa", "estud", "curso", "livro"), ("curso", "udemy", "aula", "aprend", "ingles", "english", "idioma",
                                           "espanhol", "estud", "livro", "book", "kindle", "ebook", "audiolivro",
                                           "audiobook", "leitura", "enem", "concurso", "escola", "faculdade")),
    (("negoc", "dinheiro", "financ", "empreend"), ("renda", "dinheiro", "negocio", "empreend", "invest", "marketing",
                                                   "vendas", "lucr", "monetiz", "cripto", "bitcoin", "financ", "trader")),
    (("tecno", "tech", "ia"), ("ia", "ai", "chatgpt", "gpt", "claude", "gemini", "deepseek", "deep seek", "kimi",
                               "qwen", "bot", "tecnologia", "tech", "programa", "app", "android", "iphone", "hack")),
    (("oferta", "promo", "achad"), ("oferta", "achad", "promo", "desconto", "cupom", "cashback", "barato")),
    (("imove", "imobil"), ("imovel", "imoveis", "apartamento", "aluguel", "corretor", "imobiliari")),
    (("game", "jogo", "jogos"), ("game", "jogo", "gamer", "free fire", "minecraft", "roblox", "ps5", "xbox")),
    (("desenvolv", "pessoal", "motiva", "mentalid"), ("mentalidade", "motivac", "estoic", "mindset", "disciplina",
                                                     "sucesso", "autoajuda", "habito", "produtiv", "milionari",
                                                     "superacao", "reflex", "frases")),
]


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(ch for ch in t if not unicodedata.combining(ch))


def _acertos(palavras_chave, texto: str) -> int:
    """Quantas palavras-chave aparecem no texto. Curtas (ia, fc, bot) só valem como palavra inteira."""
    palavras = re.findall(r"\w+", texto)
    n = 0
    for k in palavras_chave:
        if " " in k:
            n += k in texto
        elif len(k) <= 3:
            n += any(p in (k, k + "s") for p in palavras)
        else:
            n += any(p.startswith(k) for p in palavras)
    return n


def categoria_sugerida(titulo: str, descricao: str) -> str | None:
    """A categoria com mais acertos (nome vale o dobro da descrição), ou None se nada bate."""
    tit, desc = _norm(titulo), _norm(descricao)
    melhor, pontos = None, 0
    for c in cats():
        nome = _norm(c["nome"])
        chaves = [w for w in re.findall(r"\w+", nome) if len(w) >= 4]  # as palavras do próprio nome contam
        for pedacos, palavras in ASSUNTOS_CAT:
            if any(re.search(rf"\b{p}", nome) for p in pedacos):
                chaves += palavras
        if not chaves:
            continue
        p = 2 * _acertos(chaves, tit) + _acertos(chaves, desc)
        if p > pontos:
            melhor, pontos = c["nome"], p
    return melhor


async def tela_auto_cat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await tela(update, "🪄 Lendo o nome e a descrição de cada canal...", None)
    mudancas = {}
    for r in db.execute("SELECT chat_id, titulo, categoria FROM canais ORDER BY titulo").fetchall():
        nova = categoria_sugerida(r["titulo"], await descricao_canal(context.bot, r["chat_id"]))
        if nova and nova != r["categoria"]:
            mudancas[r["chat_id"]] = (r["titulo"], r["categoria"], nova)
    context.user_data["auto_cat"] = {k: v[2] for k, v in mudancas.items()}
    if not mudancas:
        await tela(update, "🪄 <b>Organizar automaticamente</b>\n\nTudo certo: nenhum canal precisa mudar de "
                           "categoria. Os que não deram pista nenhuma ficam onde estão.",
                   kb([B("⬅️ Categorias", "catadm")]))
        return
    linhas = [f"• {esc(curto(t, 30))}\n   {esc(de)} → <b>{esc(para)}</b>" for t, de, para in mudancas.values()]
    if len(linhas) > 40:
        linhas = linhas[:40] + [f"... e mais {len(linhas) - 40}"]
    await tela(update, f"🪄 <b>Organizar automaticamente</b>\n\nVou mudar {len(mudancas)} canais assim:\n\n"
                       + "\n".join(linhas) + "\n\nCanais sem pista nenhuma ficam onde estão. "
                       "Se algum ficar errado, troque na ficha do canal.",
               kb([B("✅ Aplicar", "autocat:ok")], [B("✖️ Cancelar", "catadm")]))


async def tela_cats_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("esperando", None)
    cont = dict(db.execute("SELECT categoria, COUNT(*) FROM canais GROUP BY categoria").fetchall())
    linhas = [[B(f"{c['nome']} ({cont.get(c['nome'], 0)})", f"catv:{c['id']}")] for c in cats()]
    linhas.append([B("🪄 Organizar automaticamente", "autocat")])
    linhas.append([B("➕ Nova categoria", "catn")])
    linhas.append([B("⬅️ Painel", "adm")])
    await tela(update, "📂 <b>Categorias</b>\n\nToque numa para trocar os nomes ou excluir. "
                       "O número é quantos canais estão nela.", InlineKeyboardMarkup(linhas))


async def tela_cat_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, i: int) -> None:
    context.user_data.pop("esperando", None)
    c = cat_por_id(i)
    if not c:
        await tela_cats_admin(update, context)
        return
    n = contar("SELECT COUNT(*) FROM canais WHERE categoria=?", c["nome"])
    await tela(update, f"📂 <b>{esc(c['nome'])}</b>\n\n"
                       f"🇧🇷 {esc(c['nome'])}\n🇺🇸 {esc(c['en'] or c['nome'])}\n🇪🇸 {esc(c['es'] or c['nome'])}\n\n"
                       f"Canais nela: {n}",
               kb([B("✏️ Trocar nomes", f"cate:{i}")], [B("🗑️ Excluir", f"catx:{i}")],
                  [B("⬅️ Categorias", "catadm")]))


def destino_exclusao(c) -> str | None:
    """Para onde vão os canais da categoria excluída: 📦 Outros, ou a primeira que sobrar."""
    outras = [x["nome"] for x in cats() if x["id"] != c["id"]]
    if not outras:
        return None
    return next((x for x in outras if "Outros" in x), outras[0])


FIXOS = {"add": "➕ Adicione seu canal", "mais": "📂 Ver mais"}
CORES_BOTAO = {"": "🎨 Automática", "primary": "🔵 Azul", "success": "🟢 Verde",
               "danger": "🔴 Vermelha", "none": "⚪ Sem cor"}


def ajustes_botoes() -> dict:
    return {r["chave"]: dict(r) for r in db.execute("SELECT * FROM botoes").fetchall()}


def rotulo_fixo(chave: str, aj: dict | None = None) -> str:
    return ((aj if aj is not None else ajustes_botoes()).get(chave) or {}).get("rotulo") or FIXOS[chave]


def original_botao(chave: str) -> str | None:
    if chave in FIXOS:
        return FIXOS[chave]
    if chave.startswith("c"):
        r = canal(int(chave[1:]))
        return r["titulo"] if r else None
    r = db.execute("SELECT texto FROM links WHERE id=?", (int(chave[1:]),)).fetchone()
    return r["texto"] if r else None


def sem_icones(teclado: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(b.text, url=b.url, style=b.style) for b in l]
                                 for l in teclado.inline_keyboard])


async def teclado_para_canal(bot, teclado: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    """Em canal o Telegram não mostra emoji animado no botão (só com @ comprado no Fragment).
    O botão sai só com o nome, do jeito que o dono escreveu (emoji incluído)."""
    return sem_icones(teclado)
    try:
        for st in await bot.get_custom_emoji_stickers(list(dict.fromkeys(ids))[:200]):
            if st.emoji:
                EMOJI_COMUM[st.custom_emoji_id] = st.emoji
    except TelegramError as e:
        log.warning("Não consegui ler os emojis animados: %s", e)
    return sem_icones(teclado)


async def tela_editar_botoes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("esperando", None)
    aj = ajustes_botoes()
    links = db.execute("SELECT * FROM links ORDER BY id").fetchall()
    canais_ = db.execute(f"SELECT * FROM canais WHERE {NA_LISTA} ORDER BY membros DESC").fetchall()
    itens_ = ([(f"l{l['id']}", l["texto"]) for l in links if l["posicao"] == "topo"]
              + [(f"c{c['chat_id']}", c["titulo"]) for c in canais_]
              + [(f"l{l['id']}", l["texto"]) for l in links if l["posicao"] != "topo"]
              + [(k, v) for k, v in FIXOS.items()])
    linhas = []
    for ch, t in itens_[:90]:
        a = aj.get(ch) or {}
        mexido = any(a.get(x) for x in ("rotulo", "cor", "emoji_id")) or (ch == "mais" and a.get("url"))
        linhas.append([B(f"{'✏️ ' if mexido else ''}{(a.get('rotulo') or t)[:50]}", f"edb:{ch}")])
    linhas.append([B("👁️ Prévia da lista", "previa"), B("⬅️ Painel", "adm")])
    await tela(update, "✏️ <b>Botões da lista</b>\n\nToque num botão para trocar o nome, a cor, "
                       "pôr um emoji animado ou (no Ver mais) o link. ✏️ = já editado.",
               InlineKeyboardMarkup(linhas))


async def tela_editar_botao(update: Update, context: ContextTypes.DEFAULT_TYPE, ch: str) -> None:
    context.user_data.pop("esperando", None)
    orig = original_botao(ch)
    if orig is None:
        await tela(update, "Botão não encontrado.", kb([B("⬅️ Botões da lista", "ed")]))
        return
    a = ajustes_botoes().get(ch) or {}
    texto = (f"✏️ <b>{esc(a.get('rotulo') or orig)}</b>\n\n"
             f"Original: {esc(orig)}\n"
             f"Cor: {CORES_BOTAO[a.get('cor') or '']}\n"
             f"Emoji animado: {'sim' if a.get('emoji_id') else 'não'}")
    if ch == "mais":
        texto += f"\nLink: {esc(a.get('url') or WEB_URL)}"
    linhas = [
        [B("✏️ Trocar nome / emoji", f"edn:{ch}")],
        [B(f"Cor: {CORES_BOTAO[a.get('cor') or '']} (trocar)", f"edc:{ch}")],
        [B("🗑️ Tirar emoji animado", f"ede:{ch}")] if a.get("emoji_id") else None,
        [B("🔗 Trocar link", f"edl:{ch}")] if ch == "mais" else None,
        [B("↩️ Voltar ao original", f"edr:{ch}")] if a else None,
        [B("👁️ Prévia da lista", "previa"), B("⬅️ Botões da lista", "ed")],
    ]
    await tela(update, texto, kb(*linhas))


def salvar_ajuste(ch: str, **campos) -> None:
    db.execute("INSERT OR IGNORE INTO botoes (chave) VALUES (?)", (ch,))
    for k, v in campos.items():
        db.execute(f"UPDATE botoes SET {k}=? WHERE chave=?", (v, ch))
    db.commit()


def tema_cores() -> str:
    m = cfg("cores")
    return m if m in CORES else CORES_ANTIGAS.get(m, "elegante")


async def tela_cores(update: Update) -> None:
    atual = tema_cores()
    linhas = [f"{'✅ ' if k == atual else ''}<b>{v[0]}</b>: {v[3]}" for k, v in CORES_TEMAS.items()]
    linhas += [f"{'✅ ' if atual == 'sorteio' else ''}<b>🎲 Sorteio</b>: um tema diferente a cada lista "
               "(só Elegante, Calmo, Sóbrio e Natural)",
               f"{'✅ ' if atual == 'nenhuma' else ''}<b>⚪ Sem cor</b>: botões neutros"]
    bts = [B(("✅ " if k == atual else "") + v, f"corset:{k}") for k, v in CORES.items()]
    await tela(update, "🎨 <b>Tema de cores da lista</b>\n\n" + "\n".join(linhas) +
               "\n\nBotão com cor própria no ✏️ Editar botões continua com a cor dele.",
               kb(*[bts[i:i + 2] for i in range(0, len(bts), 2)],
                  [B("👁️ Prévia da lista", "previa"), B("⬅️ Painel", "adm")]))


def pintar(grade: list, rodape: list) -> None:
    """Tema de cores (o Telegram só tem azul, verde, vermelho e sem cor).
    Botão largo = destaque; botões lado a lado = comuns. Sorteio escolhe um tema a cada lista."""
    modo = tema_cores()
    if modo == "sorteio":
        modo = random.choice(TEMAS_SORTEIO)
    if modo == "nenhuma":
        return
    destaque_cor, comum_cor = TEMAS[modo]
    # arrumação com botões largos (1·4·1, 1·2·1): largo = destaque. Nas outras: 1 linha a cada 3
    tem_largo = 2 <= sum(len(l) == 1 for l in grade) < len(grade)
    n_dest = 0
    for i, linha in enumerate(grade):
        destaque = len(linha) == 1 if tem_largo else i % 3 == 0
        if destaque:
            cor = destaque_cor[n_dest % len(destaque_cor)]
            n_dest += 1
        else:
            cor = comum_cor
        for j, b in enumerate(linha):
            linha[j] = InlineKeyboardButton(b.text, url=b.url, style=cor)
    rodape[0] = InlineKeyboardButton(rodape[0].text, url=rodape[0].url, style="success")
    if len(rodape) > 1:
        rodape[1] = InlineKeyboardButton(rodape[1].text, url=rodape[1].url, style="primary")


def arrumar_md(md: str) -> str:
    """"# Título ## Subtítulo" escrito numa linha só: cada # passa a começar uma linha."""
    return re.sub(r"[ \t]+(#{1,6} )", r"\n\n\1", md)


def parece_md(md: str) -> bool:
    # <tg-emoji>: emoji animado só sai animado no texto rico
    return bool(re.search(r"^(#{1,6} |\|.*\||---$)|\*\*|==|<tg-emoji", md, re.M))


async def mandar_rica(bot, chat_id: int, teclado):
    """Rich Message (Bot API 10.1): títulos, listas, tabelas, citações e a mídia dentro do texto."""
    midia, tipo = cfg("midia"), cfg("midia_tipo")
    md = cfg("descricao_md") or cfg("descricao")
    rico = {"markdown": md}
    if midia:
        tag = {"video": "video", "animation": "video"}.get(tipo, "photo")
        rico["markdown"] = f"![](tg://{tag}?id=lista)\n\n{md}"
        rico["media"] = [{"id": "lista", "media": {"type": tipo or "photo", "media": midia}}]
    return await bot.do_api_request("sendRichMessage", api_kwargs={
        "chat_id": chat_id, "rich_message": rico, "reply_markup": teclado.to_dict(),
        "protect_content": ligado("proteger")}, return_type=Message)


async def mandar_lista(bot, chat_id: int, teclado):
    try:
        return await _mandar_lista(bot, chat_id, teclado)
    except BadRequest as e:
        if "emoji" not in str(e).lower():
            raise
        log.warning("Emoji animado do botão recusado em %s: %s", chat_id, e)
        return await _mandar_lista(bot, chat_id, sem_icones(teclado))


async def _mandar_lista(bot, chat_id: int, teclado):
    if ligado("rico"):
        try:
            return await mandar_rica(bot, chat_id, teclado)
        except BadRequest as e:  # texto que o Telegram não aceitou: vai no formato comum
            log.warning("Texto rico recusado em %s: %s", chat_id, e)
    midia, tipo, texto = cfg("midia"), cfg("midia_tipo"), cfg("descricao")
    texto = texto[:1024] if midia else texto[:4096]
    extra = {"reply_markup": teclado, "protect_content": ligado("proteger")}
    if midia and tipo == "video":
        return await bot.send_video(chat_id, midia, caption=texto, **extra)
    if midia and tipo == "animation":
        return await bot.send_animation(chat_id, midia, caption=texto, **extra)
    if midia:
        return await bot.send_photo(chat_id, midia, caption=texto, **extra)
    return await bot.send_message(chat_id, texto, disable_web_page_preview=True, **extra)


async def previa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = db.execute(f"SELECT * FROM canais WHERE {NA_LISTA} ORDER BY membros DESC LIMIT ?",
                      (int(cfg("maximo")),)).fetchall()
    chat = update.effective_chat
    nc, tc, nt, tt = aplicar_giro()
    await mandar_lista(context.bot, chat.id, await teclado_para_canal(context.bot, montar_teclado(context.bot, rows)))
    vez = (f"capa {nc} de {tc}" if tc else "sem capa") + f" · texto {nt} de {tt}"
    await chat.send_message(f"👆 Assim sai a próxima lista nos canais ({vez}; {len(rows)} canais, "
                            f"arrumação {LAYOUTS[cfg('colunas')]}). Nos canais o Telegram não deixa emoji "
                            "animado no botão: vai só o nome do botão, com o emoji que você escreveu nele. "
                            "Nos grupos sai animado.",
                            reply_markup=kb([B("✏️ Editar botões", "ed"), B("⬅️ Painel", "adm")]))


async def apagar_envios(bot, tudo: bool = False) -> int:
    if tudo:
        rows = db.execute("SELECT rowid, * FROM envios").fetchall()
    else:
        rows = db.execute("SELECT rowid, * FROM envios WHERE apagar_em <= ?",
                          (agora().isoformat(),)).fetchall()
    for r in rows:
        db.execute("DELETE FROM envios WHERE rowid=?", (r["rowid"],))
        db.commit()
        try:
            await bot.delete_message(r["chat_id"], r["message_id"])
        except TelegramError:
            pass  # já apagada ou sem permissão
    return len(rows)


async def remover_pelo_dono(bot, r) -> None:
    """O dono pediu para sair: apaga a lista do canal, desativa o convite, sai do canal e avisa você."""
    chat_id = r["chat_id"]
    db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (chat_id,))  # antes de sair: mudou_status ignora
    db.commit()
    for e in db.execute("SELECT * FROM envios WHERE chat_id=?", (chat_id,)).fetchall():
        try:
            await bot.delete_message(chat_id, e["message_id"])
        except TelegramError:
            pass
    db.execute("DELETE FROM envios WHERE chat_id=?", (chat_id,))
    db.commit()
    if r["link"] and "/+" in r["link"]:
        try:
            await bot.revoke_chat_invite_link(chat_id, r["link"])
        except TelegramError:
            pass
    try:
        await bot.leave_chat(chat_id)
    except TelegramError:
        pass
    await avisar_admin(bot, f"🚪 {icone(r)} <b>{esc(r['titulo'])}</b> foi removido pelo dono.")


async def tirar_da_lista(bot, chat_id: int, motivo: str, motivo_admin: str) -> None:
    """Remove o canal, desativa o link de convite criado pelo bot e avisa o dono e você.
    motivo = chave do texto (mot_admin, mot_apagou), dito no idioma do dono."""
    r = canal(chat_id)
    if not r or not r["ativo"]:
        return
    lg = lang_de(r["dono_id"])
    db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (chat_id,))
    db.execute("DELETE FROM envios WHERE chat_id=?", (chat_id,))
    db.commit()
    convite = ""
    if r["link"] and "/+" in r["link"]:  # link de convite (canal privado), não o @ público
        try:
            await bot.revoke_chat_invite_link(chat_id, r["link"])
            convite = T(lg, "convite_off")
        except TelegramError:
            pass  # o link não foi criado pelo bot ou o bot já saiu
    sup = url_suporte()
    await avisar(bot, r["dono_id"], T(lg, "aviso_saida", t=esc(r["titulo"]), m=T(lg, motivo), c=convite),
                 kb([U(T(lg, "b_suporte"), sup)]) if sup else None)
    await avisar_admin(bot, f"🚫 {icone(r)} <b>{esc(r['titulo'])}</b> saiu da lista: {motivo_admin}",
                       kb([B("↩️ Ver canal", f"cadm:{chat_id}")]))
    log.info("Saiu da lista (%s): %s", motivo_admin, r["titulo"])


async def job_vigia(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Confere se a lista ainda está no canal. Bot não recebe aviso de mensagem apagada,
    então ele "reedita" os mesmos botões: se a mensagem sumiu, o Telegram responde
    "message to edit not found"."""
    bot = context.bot
    limite = (agora() + timedelta(minutes=5)).isoformat()  # perto da hora, quem apaga é o bot
    rows = db.execute("SELECT rowid, * FROM envios WHERE teclado IS NOT NULL AND apagar_em > ?",
                      (limite,)).fetchall()
    for r in rows:
        try:
            await bot.edit_message_reply_markup(
                r["chat_id"], r["message_id"],
                reply_markup=InlineKeyboardMarkup.de_json(json.loads(r["teclado"]), bot))
        except BadRequest as e:
            erro = str(e).lower()
            if "not found" not in erro:
                continue  # "not modified" = a lista está lá
            if not db.execute("SELECT 1 FROM envios WHERE rowid=?", (r["rowid"],)).fetchone():
                continue  # o próprio bot apagou neste meio-tempo
            await tirar_da_lista(bot, r["chat_id"], "mot_apagou", "apagou a lista antes da hora.")
        except TelegramError:
            continue  # sem acesso: a saída do bot é tratada em mudou_status
        await asyncio.sleep(0.2)


async def apagar_aviso(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Mensagem de serviço (fixou, trocou nome/foto, entrou/saiu) num canal ou grupo da lista: apaga."""
    msg = update.effective_message
    if not msg or not ligado("limpar_avisos") or not canal(msg.chat_id):
        return
    try:
        await msg.delete()
    except TelegramError:
        pass  # sem permissão de apagar


async def job_limpeza(context: ContextTypes.DEFAULT_TYPE) -> None:
    await apagar_envios(context.bot)


def sortear_impulsos(canais: list, n: int) -> list[tuple]:
    """Sorteia até n pares (anunciado, destino): ninguém aparece no próprio canal,
    cada canal é anunciado no máximo 1 vez e recebe no máximo 1 impulso por rodada."""
    origens = random.sample(canais, len(canais))
    destinos_livres = list(canais)
    pares = []
    for a in origens:
        if len(pares) >= n:
            break
        opcoes = [d for d in destinos_livres if d["chat_id"] != a["chat_id"]]
        if not opcoes:
            continue
        d = random.choice(opcoes)
        destinos_livres.remove(d)
        pares.append((a, d))
    return pares


# Manchetes estilo "matéria recomendada": curiosidade sem prometer o que o canal não entrega.
# {n} = inscritos formatado
MANCHETES_IMPULSO = [
    "O canal que ninguém te indicou (e devia)",
    "Quem entra neste canal não sai mais. Veja por quê",
    "Pouca gente fora daqui conhece este canal",
    "Achamos este canal e precisávamos te mostrar",
    "Este canal está crescendo rápido. Dá uma olhada antes de todo mundo",
    "O que você está perdendo por não seguir este canal",
    "Salve este canal antes que ele suma do seu feed",
    "Separamos um canal que vale o seu clique hoje",
    "Todo mundo que entrou aqui fez a mesma cara 😳",
    "Você vai querer ter achado este canal antes",
]


async def descricao_canal(bot, chat_id) -> str:
    try:
        return (await bot.get_chat(chat_id)).description or ""
    except TelegramError:
        return ""


# Tags do card de Impulso: palavra-chave no nome/descrição do canal -> hashtags do assunto
TAGS_ASSUNTO = [
    (("audiolivro", "audiobook", "podcast"), ["#audiolivros", "#livros"]),
    (("livro", "book", "kindle", "ebook", "e-book", "epub", "pdf", "leitura", "ler"), ["#livros", "#kindle", "#ebooks", "#leitura"]),
    (("amazon", "kindle"), ["#amazon"]),
    (("ia", "ai", "chatgpt", "gpt", "claude", "gemini", "deepseek", "deep seek", "inteligência artificial"), ["#ia", "#chatgpt", "#tecnologia"]),
    (("mentalidade", "milionári", "sucesso", "estoic", "mindset", "disciplina"), ["#mentalidade", "#sucesso", "#desenvolvimentopessoal"]),
    (("inglês", "ingles", "english", "idioma", "espanhol"), ["#inglês", "#idiomas"]),
    (("bots", "bot"), ["#bots", "#telegram"]),
    (("dinheiro", "renda", "monetiz", "lucr", "invest"), ["#dinheiro", "#rendaextra"]),
    (("bíbli", "biblic", "deus", "versos", "versículo", "religios", "oração", "fé", "jesus", "evangel"), ["#fé", "#bíblia", "#deus"]),
    (("frase", "mensage", "reflex", "motivac", "motivaç"), ["#frases", "#reflexão", "#motivação"]),
    (("amor", "coração", "romance", "paixão"), ["#amor", "#romance"]),
    (("futebol", "fc", "esporte", "gol"), ["#futebol", "#esportes"]),
    (("oferta", "achad", "promo", "desconto", "cupom", "sacolão"), ["#ofertas", "#achadinhos", "#promoção"]),
    (("curso", "udemy", "aula", "aprend"), ["#cursos", "#estudos"]),
    (("grátis", "gratis", "free"), ["#grátis"]),
    (("saúde", "saude", "fitness", "dieta", "receita"), ["#saúde", "#bemestar"]),
    (("jogo", "game", "anima grupo"), ["#jogos", "#diversão"]),
    (("filme", "série", "serie", "cinema"), ["#filmes", "#séries"]),
    (("música", "musica", "music"), ["#música"]),
    (("notícia", "noticia", "news"), ["#notícias"]),
]


def tags_canal(titulo: str, descricao: str = "", maximo: int = 5) -> str:
    def tem(k, base):  # começo de palavra; chave curta (ia, fc, gol...) só como palavra inteira
        return re.search(r"(?<!\w)" + re.escape(k) + (r"(?!\w)" if len(k) < 4 else ""), base)
    tags = []
    for base in (titulo.lower(), descricao.lower()):  # o nome do canal manda mais que a descrição
        for chaves, hashtags in TAGS_ASSUNTO:
            if any(tem(k, base) for k in chaves):
                tags += [t for t in hashtags if t not in tags]
    if not tags:  # assunto desconhecido: usa palavras do próprio nome do canal
        tags = list(dict.fromkeys("#" + w.lower() for w in re.findall(r"[^\W\d_]{4,}", titulo)))[:3]
    return " ".join(tags[:maximo])


# Botão do Impulso: sorteado a cada card, para não repetir sempre a mesma frase
CTAS_IMPULSO = [
    "🔓 Liberar meu acesso agora",
    "👀 Ver o que tem lá dentro",
    "⚡ Entrar antes de todo mundo",
    "🔥 Quero ver isso agora",
    "📲 Abrir o canal (é grátis)",
    "🎁 Pegar meu acesso grátis",
    "🚪 Entrar e dar uma espiada",
    "✨ Descobrir o canal",
    "👉 Me mostra esse canal",
    "🙌 Quero conhecer esse canal",
]
def texto_impulso(a, descricao: str = "") -> str:
    """Nome do canal com link, manchete, tags (o botão vem no teclado)."""
    return (f"👉 <a href=\"{esc(a['link'])}\"><b>{esc(a['titulo'])}</b></a>\n\n"
            f"🚀 <b>{esc(random.choice(MANCHETES_IMPULSO))}</b>\n\n"
            f"🏷️ {esc(tags_canal(a['titulo'], descricao))}")


def curto(t: str, n: int = 32) -> str:
    return t if len(t) <= n else t[:n - 1].rstrip(" |") + "…"


async def impulsionar(bot, canais: list, apagar_em: str) -> list[tuple[str, str]]:
    """Impulso: um canal sorteado aparece em outro canal da lista. Some junto com a lista."""
    feitos, por_dono = [], {}
    for a, d in sortear_impulsos(canais, int(cfg("impulsos"))):
        texto = texto_impulso(a, await descricao_canal(bot, a["chat_id"]))
        teclado = kb([U(random.choice(CTAS_IMPULSO), a["link"])],
                     [U("➕ Adicione seu canal", f"https://t.me/{bot.username}?start=lista")])
        try:
            msg = await bot.send_message(d["chat_id"], texto, parse_mode=ParseMode.HTML,
                                         reply_markup=teclado,
                                         link_preview_options=LinkPreviewOptions(is_disabled=True),
                                         protect_content=ligado("proteger"))
        except TelegramError as e:
            log.warning("Impulso falhou em %s: %s", d["titulo"], e)
            continue
        # sem teclado salvo: o vigia não confere impulso, só a lista
        db.execute("INSERT INTO envios VALUES (?,?,?,NULL)", (d["chat_id"], msg.message_id, apagar_em))
        db.commit()
        feitos.append((a["titulo"], d["titulo"]))
        por_dono.setdefault(a["dono_id"], []).append(
            f"• <b>{esc(curto(a['titulo']))}</b> → <a href=\"{esc(d['link'])}\">{esc(curto(d['titulo']))}</a> · 👥 {num(d['membros'])}")
        await asyncio.sleep(0.1)
    # um aviso só por dono, com todos os impulsos dele
    for dono, linhas in por_dono.items():
        await avisar(bot, dono, T(lang_de(dono), "impulso_tit", n=len(linhas)) + "\n\n" + "\n".join(linhas))
    return feitos


async def fazer_envio(bot) -> str:
    """Publica a lista nos canais/grupos escolhidos. Devolve o resumo."""
    await apagar_envios(bot, tudo=True)  # a lista anterior sai antes da nova entrar

    minimo, maximo = int(cfg("minimo")), int(cfg("maximo"))
    # rodízio: quem ficou mais tempo sem aparecer vem primeiro
    candidatos = db.execute(
        f"SELECT * FROM canais WHERE {NA_LISTA} "
        "ORDER BY ultimo_envio IS NOT NULL, ultimo_envio, membros DESC"
    ).fetchall()

    escolhidos = []
    for c in candidatos:
        if len(escolhidos) >= maximo:
            break
        if not aceita_tipo(c["tipo"]):
            continue
        try:
            membros = await bot.get_chat_member_count(c["chat_id"])
            eu = await bot.get_chat_member(c["chat_id"], bot.id)
        except TelegramError:
            db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (c["chat_id"],))
            continue
        if eu.status != ChatMemberStatus.ADMINISTRATOR:
            db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (c["chat_id"],))
            await avisar(bot, c["dono_id"], T(lang_de(c["dono_id"]), "nao_admin", t=esc(c["titulo"])))
            continue
        db.execute("UPDATE canais SET membros=? WHERE chat_id=?", (membros, c["chat_id"]))
        if membros < minimo:
            continue
        escolhidos.append(dict(c, membros=membros))
    db.commit()

    if len(escolhidos) < 2:
        return f"⚠️ Lista não publicada: só {len(escolhidos)} apto (precisa de pelo menos 2)."

    aplicar_giro()  # capa e texto da vez
    ordem = cfg("ordem")
    exibir = list(escolhidos)
    if ordem == "membros":
        exibir.sort(key=lambda c: c["membros"], reverse=True)
    elif ordem == "aleatoria":
        random.shuffle(exibir)
    teclado = montar_teclado(bot, exibir)
    teclado_canal = await teclado_para_canal(bot, teclado)

    apagar_em = (agora() + timedelta(hours=int(cfg("horas_apagar")))).isoformat()
    ok, falhas, enviados = 0, [], []
    for c in escolhidos:
        try:
            tec = teclado_canal if c["tipo"] == ChatType.CHANNEL else teclado
            msg = await mandar_lista(bot, c["chat_id"], tec)
            db.execute("INSERT INTO envios VALUES (?,?,?,?)", (c["chat_id"], msg.message_id, apagar_em,
                                                                  json.dumps(tec.to_dict())))
            db.execute("UPDATE canais SET ultimo_envio=? WHERE chat_id=?",
                       (agora().isoformat(), c["chat_id"]))
            ok += 1
            enviados.append(c)
            if ligado("fixar"):
                try:
                    await bot.pin_chat_message(c["chat_id"], msg.message_id, disable_notification=True)
                except TelegramError:
                    pass  # sem permissão de fixar
        except Forbidden:
            db.execute("UPDATE canais SET ativo=0 WHERE chat_id=?", (c["chat_id"],))
            falhas.append(c["titulo"])
        except TelegramError as e:
            log.warning("Falha em %s: %s", c["titulo"], e)
            falhas.append(c["titulo"])
        db.commit()
        await asyncio.sleep(0.1)  # respeita o limite do Telegram

    if ok:  # a próxima lista usa a próxima capa e o próximo texto
        set_cfg("giro", str(int(cfg("giro") or 0) + 1))
    impulsos = await impulsionar(bot, enviados, apagar_em)
    resumo = f"✅ Lista publicada em <b>{ok}</b> canais/grupos."
    if impulsos:
        resumo += "\n🚀 Impulsos: " + esc(", ".join(f"{a} → {b}" for a, b in impulsos))
    if falhas:
        resumo += "\n❌ Falhou em: " + esc(", ".join(falhas))
    return resumo


async def job_lista(context: ContextTypes.DEFAULT_TYPE) -> None:
    resumo = await fazer_envio(context.bot)
    await avisar_admin(context.bot, resumo)


def agendar(app: Application | None) -> None:
    if app is None:
        return
    for job in app.job_queue.get_jobs_by_name("lista"):
        job.schedule_removal()
    dias = tuple(sorted(int(d) for d in cfg("dias")))
    for hm in cfg("horarios").split(","):
        h, m = map(int, hm.strip().split(":"))
        app.job_queue.run_daily(job_lista, time=dtime(h, m, tzinfo=TZ), days=dias, name="lista")
    log.info("Lista agendada: %s (%s)", cfg("horarios"), texto_dias())


# ================================================================ versão web


def dados_site(bot, fotos: dict | None = None) -> dict:
    """Só campos públicos: nada de dono, chat_id ou configuração interna."""
    rows = db.execute(f"SELECT * FROM canais WHERE {NA_LISTA} ORDER BY membros DESC").fetchall()
    canais = []
    for r in rows:
        canais.append({
            "titulo": r["titulo"],
            "link": r["link"],
            "username": username_do_link(r["link"]),
            "membros": r["membros"] or 0,
            "categoria": r["categoria"] or "📦 Outros",
            "tipo": "grupo" if r["tipo"] in ("group", "supergroup") else "canal",
            "desde": r["criado_em"],
            "foto": (fotos or {}).get(r["chat_id"]),
        })
    base = f"https://t.me/{bot.username}"
    return {
        "bot": {"username": bot.username, "nome": bot.first_name,
                "adicionar_canal": (f"{base}?startchannel&admin=post_messages+delete_messages"
                                    "+edit_messages+invite_users"),
                "adicionar_grupo": f"{base}?startgroup&admin=delete_messages+pin_messages+invite_users",
                "aceita": cfg("aceita")},
        "horarios": cfg("horarios"),
        "categorias": [c["nome"] for c in cats()],
        "canais": canais,
    }


async def git(*args) -> int:
    proc = await asyncio.create_subprocess_exec(
        "git", "-c", "user.name=bot-lista", "-c", "user.email=bot-lista@users.noreply.github.com",
        *args, cwd=PASTA, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode:
        log.warning("git %s: %s", args[0], err.decode(errors="ignore")[-300:])
    return proc.returncode


FOTOS: dict = {}  # chat_id -> "fotos/x.jpg" no site (preenchido pelo job_site)


async def baixar_fotos(bot) -> dict:
    """Foto de cada canal pela API do bot, salva em docs/fotos/<id único>.jpg.
    O nome muda quando o dono troca a foto; as que ninguém usa mais são apagadas."""
    pasta = ARQ_SITE.parent / "fotos"
    pasta.mkdir(parents=True, exist_ok=True)
    fotos = {}
    for r in db.execute(f"SELECT chat_id FROM canais WHERE {NA_LISTA}").fetchall():
        try:
            chat = await bot.get_chat(r["chat_id"])
            if not chat.photo:
                continue
            nome = f"{chat.photo.small_file_unique_id}.jpg"
            if not (pasta / nome).exists():
                arq = await bot.get_file(chat.photo.small_file_id)
                await arq.download_to_drive(pasta / nome)
            fotos[r["chat_id"]] = f"fotos/{nome}"
        except TelegramError as e:
            log.info("Foto de %s: %s", r["chat_id"], e)
    FOTOS.clear()
    FOTOS.update(fotos)
    usadas = {Path(f).name for f in fotos.values()}
    for f in pasta.glob("*.jpg"):
        if f.name not in usadas:
            f.unlink()
    return fotos


async def job_site(context: ContextTypes.DEFAULT_TYPE) -> None:
    novo = dados_site(context.bot, await baixar_fotos(context.bot))
    try:
        velho = json.loads(ARQ_SITE.read_text(encoding="utf-8"))
        velho.pop("atualizado", None)
    except (OSError, ValueError):
        velho = None
    if velho == novo:
        return
    novo["atualizado"] = agora().isoformat(timespec="minutes")
    ARQ_SITE.parent.mkdir(exist_ok=True)
    ARQ_SITE.write_text(json.dumps(novo, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("Site: canais.json atualizado (%s canais).", len(novo["canais"]))
    if os.environ.get("GITHUB_ACTIONS") == "true":  # na nuvem, publica no GitHub Pages
        await git("add", "-A", "docs")
        if await git("commit", "-m", "site: lista atualizada") == 0:
            await git("pull", "--rebase", "-X", "theirs")
            await git("push")


async def ao_iniciar(app: Application) -> None:
    agendar(app)
    app.job_queue.run_repeating(job_site, interval=1800, first=15)
    app.job_queue.run_repeating(job_vigia, interval=600, first=60)
    try:
        await app.bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp("Lista", WebAppInfo(WEB_URL)))
    except TelegramError as e:
        log.warning("Botão do Mini App: %s", e)
    app.job_queue.run_repeating(job_limpeza, interval=300, first=10)
    await ligar_busca()
    # No GitHub Actions cada rodada dura no máximo 6 h: sai antes, a próxima assume.
    limite = int(os.environ.get("LIMITE_MIN", "0") or 0)
    if limite:
        app.job_queue.run_once(parar, limite * 60)
        log.info("Rodada limitada a %s min.", limite)


async def parar(context: ContextTypes.DEFAULT_TYPE) -> None:
    log.info("Fim da rodada; salvando e saindo.")
    context.application.stop_running()


async def erro(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.warning("Erro: %s", context.error)


# ================================================================ main


def main() -> None:
    if not TOKEN or not ADMIN_ID:
        raise SystemExit("Preencha BOT_TOKEN e ADMIN_ID no arquivo .env (veja .env.exemplo).")

    app = Application.builder().token(TOKEN).post_init(ao_iniciar).concurrent_updates(True).build()
    privado = filters.ChatType.PRIVATE

    app.add_handler(TypeHandler(Update, registrar_usuario), group=-1)
    app.add_handler(ChatMemberHandler(mudou_status, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("start", cmd_start, privado))
    app.add_handler(CommandHandler("admin", cmd_admin, privado))
    app.add_handler(CommandHandler("publicar", cmd_publicar, privado))
    app.add_handler(CommandHandler("add", cmd_add, privado))
    app.add_handler(CommandHandler("buscar", cmd_buscar, privado))
    app.add_handler(CallbackQueryHandler(botoes))
    app.add_handler(InlineQueryHandler(inline))
    app.add_handler(MessageHandler(privado & ~filters.COMMAND, mensagem_privada))
    app.add_handler(MessageHandler(~privado & filters.StatusUpdate.ALL, apagar_aviso))
    app.add_error_handler(erro)

    log.info("Bot rodando. Ctrl+C para parar.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
