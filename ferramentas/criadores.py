"""Robô dos criadores da Fusion Hub. Roda no GitHub Actions do repositório público.

Cada execução olha tudo de novo (cadastros, jogos enviados e versões novas), então um aviso perdido não faz falta.
Nunca abre nem executa o jogo recebido. Quem autoriza é só o dono do repositório, com a etiqueta "aprovado".

  python ferramentas/criadores.py           confere, publica e responde
  python ferramentas/criadores.py juntar    só refaz catalogo.json e index.html com os jogos dos criadores
"""
import glob, hashlib, html, io, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, zipfile

REPO = os.environ.get('GITHUB_REPOSITORY', 'PauloHenriqueXD/fusion-hub')
DONO = REPO.split('/')[0]
ARQUIVO_MAXIMO = 2_000_000_000
PACOTES_RESERVADOS = ('com.criticalpulse.', 'com.fusionhub.')
NOMES_RESERVADOS = ('fusion hub', 'fusionhub', 'paulohenriquexd')
DADOS = re.compile(r'<!--conferido (\{.*?\})-->')


class Problema(Exception):
    """Algo que o criador precisa corrigir. O texto vai para ele."""


class Temporario(Exception):
    """Falha passageira: tenta de novo na próxima execução."""


# ---------------------------------------------------------------------- GitHub

class GitHub:
    def __init__(self, token): self.token = token

    def pedir(self, metodo, caminho, dados=None, bruto=False):
        pedido = urllib.request.Request('https://api.github.com' + caminho, method=metodo,
                                        data=None if dados is None else json.dumps(dados).encode())
        pedido.add_header('Authorization', 'Bearer ' + self.token)
        pedido.add_header('Accept', 'application/vnd.github.raw+json' if bruto else 'application/vnd.github+json')
        pedido.add_header('User-Agent', 'fusion-hub')
        try:
            with urllib.request.urlopen(pedido, timeout=60) as resposta:
                corpo = resposta.read(20_000_000)
                return corpo if bruto else json.loads(corpo) if corpo else None
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            raise Temporario(f'GitHub respondeu {e.code} em {caminho}')
        except OSError as e: raise Temporario(str(e))

    def lista(self, caminho):
        tudo, pagina = [], 1
        while True:
            parte = self.pedir('GET', f'{caminho}{"&" if "?" in caminho else "?"}per_page=100&page={pagina}') or []
            tudo += parte
            if len(parte) < 100: return tudo
            pagina += 1

    def baixar(self, url, destino):
        """Sem a nossa senha: os arquivos dos criadores são públicos."""
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'fusion-hub'}), timeout=120) as r, open(destino, 'wb') as f:
                shutil.copyfileobj(r, f, 1 << 20)
        except OSError as e: raise Temporario(f'não baixou {url}: {e}')


# ---------------------------------------------------------------------- Arquivos guardados no repositório

def ler(caminho, padrao=None):
    if not os.path.exists(caminho): return padrao
    with open(caminho, encoding='utf-8-sig') as f: return json.load(f)


def gravar(caminho, dados):
    os.makedirs(os.path.dirname(caminho) or '.', exist_ok=True)
    with open(caminho, 'w', encoding='utf-8', newline='\n') as f: json.dump(dados, f, ensure_ascii=False, indent=1)


def jogos_dos_criadores():
    """Por ordem de chegada na loja."""
    return sorted((ler(p) for p in glob.glob('criadores/jogos/*.json')), key=lambda j: j['controle']['pedido'])


def juntar():
    catalogo = ler('catalogo.json')
    da_casa = [g for g in catalogo['games'] if not g.get('partner')]
    deles = [j['jogo'] for j in jogos_dos_criadores()]
    catalogo['games'] = da_casa + deles
    gravar('catalogo.json', catalogo)
    cartoes = ''
    for g in deles:
        onde = 'Windows e Android' if g.get('windows') and g.get('android') else 'Windows' if g.get('windows') else 'Android'
        cartoes += (f'<article><img src="{g["cover"]}" alt="" loading="lazy"><div><h3>{html.escape(g["name"])}</h3>'
                    f'<p class="by">por <strong>{html.escape(g["developer"])}</strong></p><p>{html.escape(g["tagline"])}</p>'
                    f'<p class="small">{onde}</p></div></article>\n')
    with open('index.html', encoding='utf-8') as f: pagina = f.read()
    antes, resto = pagina.split('<!--criadores-->')
    depois = resto.split('<!--/criadores-->')[1]
    with open('index.html', 'w', encoding='utf-8', newline='\n') as f:
        f.write(f'{antes}<!--criadores-->\n{cartoes}<!--/criadores-->{depois}')


# ---------------------------------------------------------------------- Conferência de um jogo

def texto(dados, campo, maximo, minimo=1):
    valor = dados.get(campo)
    if not isinstance(valor, str) or not minimo <= len(valor.strip()) <= maximo:
        raise Problema(f'`{campo}` no `fusionhub.json` deve ter de {minimo} a {maximo} letras.')
    return ''.join(c for c in valor.strip() if c == '\n' or c.isprintable())


def versao_de(etiqueta):
    partes = re.fullmatch(r'v(\d{1,4})\.(\d{1,4})\.(\d{1,4})', etiqueta or '')
    return tuple(map(int, partes.groups())) if partes else None


def ferramenta(*comando):
    r = subprocess.run(comando, capture_output=True, text=True, encoding='utf-8', errors='replace')
    return r.returncode, r.stdout + r.stderr


def ferramentas_android():
    sdk = os.environ.get('ANDROID_HOME') or os.environ['ANDROID_SDK_ROOT']
    pasta = max(glob.glob(os.path.join(sdk, 'build-tools', '*')), key=lambda p: [int(n) for n in re.findall(r'\d+', os.path.basename(p))])
    java = os.path.join(os.environ['JAVA_HOME'], 'bin', 'java') if os.environ.get('JAVA_HOME') else 'java'
    return shutil.which('aapt2', path=pasta), java, os.path.join(pasta, 'lib', 'apksigner.jar')


def ler_apk(caminho):
    aapt2, java, assinador = ferramentas_android()
    codigo, info = ferramenta(aapt2, 'dump', 'badging', caminho)
    pacote = re.search(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'", info)
    if codigo or not pacote: raise Problema('Não consegui ler o APK. Ele foi gerado corretamente?')
    if 'application-debuggable' in info: raise Problema('O APK é de teste (debug). Gere a versão final (release).')
    minimo = re.search(r"^(?:minSdkVersion|sdkVersion):'(\d+)'", info, re.M)
    codigo, assinatura = ferramenta(java, '-jar', assinador, 'verify', '--print-certs', caminho)
    certificado = re.search(r'certificate SHA-256 digest: ([0-9a-f]{64})', assinatura)
    if codigo or not certificado: raise Problema('A assinatura do APK não é válida.')
    if 'CN=Android Debug' in assinatura: raise Problema('O APK usa a chave de teste do Android. Assine com uma chave sua e definitiva.')
    return dict(pacote=pacote[1], codigo=int(pacote[2]), versao=pacote[3], assinatura=certificado[1],
                minimo=int(minimo[1]) if minimo else 1, permissoes=sorted(set(re.findall(r"uses-permission[^:]*: name='([^']+)'", info))))


def ler_zip(caminho, programa):
    try:
        with zipfile.ZipFile(caminho) as z: itens = z.infolist()
    except zipfile.BadZipFile: raise Problema('O arquivo de Windows não é um zip válido.')
    if any('..' in i.filename.replace('\\', '/').split('/') or i.filename.startswith(('/', '\\')) or ':' in i.filename for i in itens):
        raise Problema('O zip tem um caminho de arquivo inválido.')
    if sum(i.filename.rsplit('/', 1)[-1].lower() == programa.lower() for i in itens) != 1:
        raise Problema(f'O zip deve ter exatamente um `{programa}`, o nome que está em `programa` no `fusionhub.json`.')
    total = sum(i.file_size for i in itens)
    if total > 30_000_000_000: raise Problema('O jogo descompactado passa de 30 GB.')
    return total, sorted(i.filename for i in itens if re.search(r'\.(exe|bat|cmd|ps1|vbs|msi|scr|lnk|com)$', i.filename, re.I))


def antivirus(caminho):
    """Instala o ClamAV só quando há arquivo para olhar."""
    if not shutil.which('clamscan'):
        for comando in (['sudo', 'apt-get', 'update', '-q'], ['sudo', 'apt-get', 'install', '-yq', 'clamav'], ['sudo', 'systemctl', 'stop', 'clamav-freshclam']):
            ferramenta(*comando)
        ferramenta('sudo', 'freshclam', '--quiet')
    if not shutil.which('clamscan'): raise Temporario('antivírus indisponível')
    codigo, saida = ferramenta('clamscan', '--no-summary', '--max-filesize=2000M', '--max-scansize=2000M', caminho)
    if codigo == 1: raise Problema('O antivírus acusou um problema: `' + saida.strip().rsplit(':', 1)[-1].strip()[:80] + '`.')
    if codigo: raise Temporario('o antivírus não conseguiu conferir: ' + saida[-200:])


def imagem(gh, repo, caminho, tamanho, campo):
    from PIL import Image, ImageOps
    if not isinstance(caminho, str) or not re.fullmatch(r'[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*\.(jpg|jpeg|png)', caminho):
        raise Problema(f'O endereço da imagem em `{campo}` deve ser simples, como `imagens/capa.jpg`.')
    dados = gh.pedir('GET', f'/repos/{repo}/contents/{caminho}', bruto=True)
    if not dados: raise Problema(f'Não achei a imagem `{caminho}` no repositório.')
    try:
        Image.MAX_IMAGE_PIXELS = 40_000_000
        original = Image.open(io.BytesIO(dados), formats=('JPEG', 'PNG')); original.load()
        # Refeita do zero: só os pontos da imagem passam, nada escondido no arquivo
        quadro = Image.new('RGB', tamanho, (18, 21, 28))
        cabe = ImageOps.contain(original.convert('RGBA'), tamanho)
        quadro.paste(cabe, ((tamanho[0] - cabe.width) // 2, (tamanho[1] - cabe.height) // 2), cabe)
    except Exception: raise Problema(f'Não consegui abrir a imagem `{caminho}`. Use JPG ou PNG de até 40 megapixels.')
    saida = io.BytesIO(); quadro.save(saida, 'JPEG', quality=86)
    return saida.getvalue()


def conferir(gh, repositorio, criador, anterior=None):
    """Baixa a última versão publicada e devolve (registro do jogo, imagens, relatório)."""
    repo = repositorio['full_name']
    lancamento = gh.pedir('GET', f'/repos/{repo}/releases/latest')
    if not lancamento: raise Problema('O repositório ainda não tem uma versão publicada em *Releases*.')
    numero = versao_de(lancamento['tag_name'])
    if not numero: raise Problema('A etiqueta da versão deve ser como `v1.0.0`.')
    versao = '.'.join(map(str, numero))

    bruto = gh.pedir('GET', f'/repos/{repo}/contents/fusionhub.json', bruto=True)
    if not bruto: raise Problema('Não achei o arquivo `fusionhub.json` no repositório.')
    try: dados = json.loads(bruto.decode('utf-8-sig'))
    except ValueError: raise Problema('O `fusionhub.json` está com erro de escrita. Confira vírgulas e aspas.')
    if not isinstance(dados, dict): raise Problema('O `fusionhub.json` deve seguir o modelo.')

    ident = dados.get('id')
    if not isinstance(ident, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{1,38})[a-z0-9]', ident) or ident == 'meu-jogo' or ident in ('criadores', 'ferramentas', 'fonts'):
        raise Problema('O `id` deve ser só seu, com letras minúsculas, números e hífen, como `corrida-maluca`.')
    if anterior and ident != anterior['jogo']['id']: raise Problema(f'O `id` não pode mudar depois de aprovado. Era `{anterior["jogo"]["id"]}`.')
    outros = [g for g in ler('catalogo.json')['games'] + [j['jogo'] for j in jogos_dos_criadores()] if not (anterior and g['id'] == ident)]
    if any(g['id'] == ident or (g.get('windows') or {}).get('folder', '').lower() == ident for g in outros): raise Problema(f'Já existe um jogo com o id `{ident}`.')

    novidades = dados.get('novidades') or []
    if not isinstance(novidades, list) or len(novidades) > 10: raise Problema('`novidades` deve ser uma lista com até 10 frases.')
    telas = dados.get('telas') or []
    if not isinstance(telas, list) or not 1 <= len(telas) <= 6: raise Problema('`telas` deve ter de 1 a 6 imagens do jogo.')
    jogo = dict(id=ident, name=texto(dados, 'nome', 40), developer=criador['nome'], tagline=texto(dados, 'frase', 120), description=texto(dados, 'descricao', 2000, 20),
                news=[texto({'novidades': n}, 'novidades', 200) for n in novidades], partner=True)

    anexos = {tipo: [a for a in lancamento['assets'] if a['name'].lower().endswith('.' + tipo)] for tipo in ('zip', 'apk')}
    if not anexos['zip'] and not anexos['apk']: raise Problema(f'A versão {versao} não tem zip de Windows nem APK de Android anexado.')
    relatorio, controle = [], dict(repositorio=repositorio['id'], dono=repositorio['owner']['id'], assinatura=None)
    with tempfile.TemporaryDirectory() as pasta:
        for tipo, lista in anexos.items():
            if not lista: continue
            if len(lista) > 1: raise Problema(f'Anexe só um arquivo `.{tipo}` por versão.')
            anexo = lista[0]
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', anexo['name']): raise Problema('Use só letras sem acento, números, ponto, hífen e sublinhado no nome dos arquivos.')
            if not 0 < anexo['size'] <= ARQUIVO_MAXIMO: raise Problema('Cada arquivo pode ter até 2 GB.')
            url = f'https://github.com/{repo}/releases/download/{lancamento["tag_name"]}/{anexo["name"]}'
            local = os.path.join(pasta, 'arquivo.' + tipo)
            gh.baixar(url, local)
            soma = hashlib.sha256()
            with open(local, 'rb') as f:
                for parte in iter(lambda: f.read(1 << 20), b''): soma.update(parte)
            construcao = dict(version=versao, url=url, size=os.path.getsize(local), sha256=soma.hexdigest())
            if construcao['size'] != anexo['size']: raise Temporario('download incompleto')
            mega = f'{max(1, construcao["size"] / 1e6):.0f} MB'
            if tipo == 'zip':
                programa = dados.get('programa')
                if not isinstance(programa, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _-]{0,60}\.exe', programa): raise Problema('Escreva em `programa` o nome do jogo no Windows, como `MeuJogo.exe`.')
                total, programas = ler_zip(local, programa)
                jogo['windows'] = dict(construcao, installedSize=total, folder=ident, exe=programa)
                relatorio.append(f'**Windows:** {mega}. Programas dentro do zip: ' + ', '.join(f'`{p}`' for p in programas[:15]) + (' e outros' if len(programas) > 15 else ''))
            else:
                apk = ler_apk(local)
                if apk['pacote'].startswith(PACOTES_RESERVADOS) or not re.fullmatch(r'[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+', apk['pacote']): raise Problema('O pacote do APK deve ser seu e em letras minúsculas, como `com.seunome.meujogo`.')
                if any((g.get('android') or {}).get('package') == apk['pacote'] for g in outros): raise Problema(f'O pacote `{apk["pacote"]}` já é de outro jogo.')
                if apk['versao'] != versao: raise Problema(f'A versão dentro do APK é `{apk["versao"]}`, mas a etiqueta é `v{versao}`.')
                if apk['codigo'] < 1: raise Problema('O `versionCode` do APK deve ser maior que zero.')
                antes = anterior and anterior['jogo'].get('android')
                if antes:
                    if apk['pacote'] != antes['package']: raise Problema(f'O pacote do APK mudou. Era `{antes["package"]}`.')
                    if apk['assinatura'] != anterior['controle']['assinatura']: raise Problema('O APK foi assinado com outra chave. Use a mesma da primeira versão, senão os celulares recusam a atualização.')
                    if apk['codigo'] <= antes['versionCode']: raise Problema(f'O `versionCode` deve ser maior que {antes["versionCode"]}.')
                controle['assinatura'] = apk['assinatura']
                jogo['android'] = dict(construcao, versionCode=apk['codigo'], package=apk['pacote'])
                relatorio.append(f'**Android:** {mega}, nível mínimo da API {apk["minimo"]}. Permissões: ' + (', '.join(f'`{p.replace("android.permission.", "")}`' for p in apk['permissoes']) or 'nenhuma'))
            antivirus(local)
    if anterior:
        for tipo, nome in (('windows', 'Windows'), ('android', 'Android')):
            if anterior['jogo'].get(tipo) and not jogo.get(tipo): raise Problema(f'A versão {versao} veio sem o arquivo de {nome}, que a anterior tinha.')

    imagens = {'capa.jpg': imagem(gh, repo, dados.get('capa'), (1600, 900), 'capa')}
    for i, tela in enumerate(telas, 1): imagens[f'tela{i}.jpg'] = imagem(gh, repo, tela, (960, 540), 'telas')
    enderecos = [f'{ident}/{n}?v={hashlib.sha256(d).hexdigest()[:8]}' for n, d in imagens.items()]
    jogo.update(cover=enderecos[0], screenshots=enderecos[1:])
    return dict(jogo=jogo, controle=controle), imagens, relatorio


# ---------------------------------------------------------------------- Pedidos (issues) e versões novas

def campo(pedido, titulo):
    achado = re.search(r'^### ' + re.escape(titulo) + r'\s*\n+(.+?)(?=\n### |\Z)', (pedido['body'] or '').replace('\r', ''), re.S | re.M)
    return achado[1].strip() if achado else ''


class Robo:
    def __init__(self, gh, enviar):
        self.gh, self.enviar = gh, enviar
        self.criadores = ler('criadores/criadores.json', {})
        self.mudou, self.respostas = [], []

    def etiquetas(self, pedido): return {e['name'] for e in pedido['labels']}

    def responder(self, numero, mensagem, por=(), tirar=(), fechar=False):
        """Fica guardado: só é enviado depois que a loja foi atualizada."""
        def agora():
            base = f'/repos/{REPO}/issues/{numero}'
            self.gh.pedir('POST', base + '/comments', dict(body=mensagem))
            if por: self.gh.pedir('POST', base + '/labels', dict(labels=list(por)))
            for e in tirar: self.gh.pedir('DELETE', base + '/labels/' + urllib.parse.quote(e))
            if fechar: self.gh.pedir('PATCH', base, dict(state='closed'))
        self.respostas.append(agora)

    def foi_o_dono(self, pedido, etiqueta):
        eventos = [e for e in self.gh.lista(f'/repos/{REPO}/issues/{pedido["number"]}/events') if e['event'] == 'labeled' and e['label']['name'] == etiqueta]
        return bool(eventos) and eventos[-1]['actor']['login'].lower() == DONO.lower()

    def comentarios(self, pedido): return self.gh.lista(f'/repos/{REPO}/issues/{pedido["number"]}/comments')

    def espera_correcao(self, pedido):
        """Com a etiqueta "corrigir", só olha de novo depois que o criador comentar."""
        if 'corrigir' not in self.etiquetas(pedido): return False
        conversa = self.comentarios(pedido)
        return not conversa or conversa[-1]['user']['id'] != pedido['user']['id']

    def salvar(self, registro, imagens):
        pasta = registro['jogo']['id']
        shutil.rmtree(pasta, ignore_errors=True); os.makedirs(pasta)
        for nome, dados in imagens.items():
            with open(os.path.join(pasta, nome), 'wb') as f: f.write(dados)
        gravar(f'criadores/jogos/{pasta}.json', registro)

    def apagar(self, jogo):
        os.remove(f'criadores/jogos/{jogo["id"]}.json'); shutil.rmtree(jogo['id'], ignore_errors=True)
        self.mudou.append(f'Remove {jogo["id"]}')

    # -------------------------------------------------------------- Cadastro de criador

    def cadastro(self, pedido):
        autor, marcas = pedido['user'], self.etiquetas(pedido)
        conhecido = self.criadores.get(str(autor['id']))
        if self.espera_correcao(pedido): return
        nome = ' '.join(campo(pedido, 'Nome de criador').split())
        erro = None
        if not 2 <= len(nome) <= 40 or not nome.isprintable() or re.search(r'[<>@`\[\]]', nome): erro = 'O nome de criador deve ter de 2 a 40 letras, sem símbolos especiais.'
        elif nome.casefold() in NOMES_RESERVADOS or any(c['nome'].casefold() == nome.casefold() and i != str(autor['id']) for i, c in self.criadores.items()): erro = 'Esse nome de criador já está em uso.'
        if erro:
            return self.responder(pedido['number'], erro + '\n\nEdite o pedido acima e comente aqui para eu olhar de novo.', por=['corrigir'])
        if conhecido:
            conhecido.update(nome=nome, login=autor['login'])
            for registro in jogos_dos_criadores():
                if registro['controle']['dono'] == autor['id']:
                    registro['jogo']['developer'] = nome; gravar(f'criadores/jogos/{registro["jogo"]["id"]}.json', registro)
            self.mudou.append('Atualiza o nome de um criador')
            return self.responder(pedido['number'], f'Pronto, seu nome de criador agora é **{nome}**.', fechar=True)
        if 'aprovado' in marcas and self.foi_o_dono(pedido, 'aprovado'):
            self.criadores[str(autor['id'])] = dict(nome=nome, login=autor['login'], pedido=pedido['number'])
            self.mudou.append('Adiciona um criador')
            return self.responder(pedido['number'], f'Cadastro aprovado. Bem-vindo à Fusion Hub, **{nome}**!\n\nAgora prepare seu jogo com o '
                                  f'[guia dos criadores](https://{DONO.lower()}.github.io/{REPO.split("/")[1]}/criadores.html) e envie o link dele.', tirar=['aguardando', 'corrigir'], fechar=True)
        if 'aguardando' not in marcas:
            self.responder(pedido['number'], f'Pedido recebido. Agora é só esperar a aprovação.\n\n@{DONO}: se você conhece esta pessoa e confia nela, coloque a etiqueta `aprovado`. '
                           'Depois do primeiro jogo aprovado, as versões novas dela entram na loja sozinhas.', por=['aguardando'], tirar=['corrigir'] if 'corrigir' in marcas else [])

    # -------------------------------------------------------------- Jogo novo

    def achar_repositorio(self, pedido):
        link = campo(pedido, 'Link do jogo no GitHub').strip('<> ')
        achado = re.match(r'https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)', link) or re.match(r'https://([A-Za-z0-9-]+)\.github\.io/([A-Za-z0-9._-]+)', link)
        repositorio = achado and self.gh.pedir('GET', f'/repos/{achado[1]}/{achado[2].removesuffix(".git")}')
        if not repositorio or repositorio.get('private'): raise Problema('Não achei esse repositório. Envie o link de um repositório público, como `https://github.com/voce/seu-jogo`.')
        if repositorio['owner']['id'] != pedido['user']['id']: raise Problema('O repositório deve estar na mesma conta do GitHub que faz este pedido.')
        return repositorio

    def jogo_novo(self, pedido):
        autor, marcas, numero = pedido['user'], self.etiquetas(pedido), pedido['number']
        criador = self.criadores.get(str(autor['id']))
        if not criador: return self.responder(numero, 'Só criadores cadastrados podem enviar jogos. Peça o cadastro primeiro e envie de novo depois da aprovação.', fechar=True)
        aprovado = 'aprovado' in marcas
        if aprovado and not self.foi_o_dono(pedido, 'aprovado'): return
        if not aprovado and ('aguardando' in marcas or self.espera_correcao(pedido)): return
        try:
            repositorio = self.achar_repositorio(pedido)
            if any(j['controle']['repositorio'] == repositorio['id'] for j in jogos_dos_criadores()):
                return self.responder(numero, 'Este jogo já está na loja. Versões novas entram sozinhas: basta publicar no seu GitHub.', tirar=[e for e in ('aguardando', 'aprovado') if e in marcas], fechar=True)
            registro, imagens, relatorio = conferir(self.gh, repositorio, criador)
        except Problema as e:
            return self.responder(numero, f'{e}\n\nDepois de corrigir, comente aqui para eu conferir de novo.', por=['corrigir'], tirar=[m for m in ('aguardando', 'aprovado') if m in marcas])
        jogo = registro['jogo']
        somas = {t: jogo[t]['sha256'] for t in ('windows', 'android') if t in jogo}
        if aprovado:
            vistos = [m[1] for c in self.comentarios(pedido) if c['user']['login'] == 'github-actions[bot]' for m in DADOS.finditer(c['body'])]
            if vistos and json.loads(vistos[-1]) == somas:
                registro['controle'].update(pedido=numero, aviso=None)
                self.salvar(registro, imagens); self.mudou.append(f'Adiciona {jogo["id"]} {registro_versao(registro)}')
                return self.responder(numero, f'**{jogo["name"]}** foi aprovado e está na loja!\n\nPara as próximas versões, basta publicar no seu GitHub com uma etiqueta maior, como `v1.0.1`. '
                                      'Elas entram sozinhas em até uma hora, e eu aviso aqui.', tirar=['aguardando'], fechar=True)
        links = '\n'.join(f'- [{"Windows" if t == "windows" else "Android"}]({jogo[t]["url"]})' for t in somas)
        inicio = f'Os arquivos mudaram depois da última conferência, então a aprovação precisa ser refeita.\n\n' if aprovado else ''
        self.responder(numero, f'{inicio}## {jogo["name"]} {registro_versao(registro)}, por {criador["nome"]}\n\nA conferência automática não achou problemas.\n\n' + '\n\n'.join(relatorio) +
                       f'\n\n@{DONO}: baixe, teste o jogo e, se estiver tudo certo, coloque a etiqueta `aprovado`. A conferência ajuda, mas não garante que um jogo é seguro.\n\n{links}\n\n'
                       f'<!--conferido {json.dumps(somas)}-->', por=['aguardando'], tirar=[m for m in ('corrigir', 'aprovado') if m in marcas])

    # -------------------------------------------------------------- Versões novas de jogos aprovados

    def versao_nova(self, registro):
        controle, jogo = registro['controle'], registro['jogo']
        criador = self.criadores.get(str(controle['dono']))
        repositorio = criador and self.gh.pedir('GET', f'/repositories/{controle["repositorio"]}')
        if not repositorio or repositorio['owner']['id'] != controle['dono']:
            return self.avisar(registro, 'sumiu', 'Não encontro mais o repositório deste jogo na conta do criador. A versão atual continua na loja, mas o download pode falhar.')
        lancamento = self.gh.pedir('GET', f'/repos/{repositorio["full_name"]}/releases/latest')
        if not lancamento: return
        numero = versao_de(lancamento['tag_name'])
        if numero and numero <= versao_de('v' + registro_versao(registro)): return
        # O mesmo problema não é conferido nem avisado duas vezes: só depois de mexerem na versão
        marca = f'{lancamento["id"]} ' + ' '.join(sorted(f'{a["id"]}' for a in lancamento['assets'])) + ' ' + repositorio.get('pushed_at', '')
        if controle.get('aviso') == marca: return
        try: novo, imagens, relatorio = conferir(self.gh, repositorio, criador, registro)
        except Problema as e: return self.avisar(registro, marca, f'A versão `{lancamento["tag_name"]}` não entrou na loja. {e}\n\nCorrija e publique de novo. A versão {registro_versao(registro)} continua na loja.')
        novo['controle'].update(pedido=controle['pedido'], aviso=None, assinatura=novo['controle']['assinatura'] or controle['assinatura'])
        self.salvar(novo, imagens); self.mudou.append(f'Atualiza {jogo["id"]} para {registro_versao(novo)}')
        self.responder(controle['pedido'], f'**{novo["jogo"]["name"]} {registro_versao(novo)}** está na loja.\n\n' + '\n\n'.join(relatorio))

    def avisar(self, registro, marca, mensagem):
        if registro['controle'].get('aviso') == marca: return
        registro['controle']['aviso'] = marca
        gravar(f'criadores/jogos/{registro["jogo"]["id"]}.json', registro)
        self.mudou.append(f'Anota aviso de {registro["jogo"]["id"]}')
        self.responder(registro['controle']['pedido'], mensagem)

    # -------------------------------------------------------------- Retirar

    def retirar(self, pedido):
        if not self.foi_o_dono(pedido, 'retirar'): return
        numero, autor = pedido['number'], pedido['user']['id']
        do_criador = 'cadastro' in self.etiquetas(pedido)
        if do_criador and self.criadores.pop(str(autor), None): self.mudou.append('Remove um criador')
        for registro in jogos_dos_criadores():
            if registro['controle']['pedido'] == numero or (do_criador and registro['controle']['dono'] == autor): self.apagar(registro['jogo'])
        self.responder(numero, 'O cadastro e os jogos deste criador saíram da loja.' if do_criador else 'Este jogo saiu da loja.',
                       por=['retirado'], tirar=[e for e in ('retirar', 'aprovado', 'aguardando', 'corrigir') if e in self.etiquetas(pedido)], fechar=True)

    # -------------------------------------------------------------- Tudo

    def rodar(self):
        falhas = []

        def cada(itens, fazer):
            for item in itens:
                try: fazer(item)
                except Exception as e: falhas.append(f'{type(e).__name__}: {e}'); print('FALHA', falhas[-1], file=sys.stderr)  # um item com falha não para os outros

        def abertos(etiqueta, estado='open'):
            return [p for p in reversed(self.gh.lista(f'/repos/{REPO}/issues?state={estado}&labels={etiqueta}')) if 'pull_request' not in p]

        saindo = abertos('retirar', 'all')
        cada(saindo, self.retirar)
        fora = {p['number'] for p in saindo}
        cada([p for p in abertos('cadastro') if p['number'] not in fora], self.cadastro)
        cada([p for p in abertos('jogo') if p['number'] not in fora], self.jogo_novo)
        cada(jogos_dos_criadores(), self.versao_nova)
        if self.mudou:
            gravar('criadores/criadores.json', self.criadores)
            juntar()
            self.enviar(self.mudou)
        cada(self.respostas, lambda r: r())
        return falhas


def registro_versao(registro): return (registro['jogo'].get('windows') or registro['jogo']['android'])['version']


def enviar_para_o_github(mudancas):
    def git(*a): subprocess.run(['git', *a], check=True)
    git('config', 'user.name', 'github-actions[bot]'); git('config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
    git('add', '-A'); git('commit', '-q', '-m', '; '.join(mudancas)[:200]); git('push', '-q')


def main():
    if sys.argv[1:] == ['juntar']: return juntar()
    gh = GitHub(os.environ['GH_TOKEN'])
    robo = Robo(gh, enviar_para_o_github)
    falhas = robo.rodar()
    if robo.mudou:
        # O envio costuma publicar a página sozinho. Só pede se não publicou: pedir junto cancela a outra e gera aviso de erro
        commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
        time.sleep(60)
        if not any(p['commit'] == commit for p in gh.pedir('GET', f'/repos/{REPO}/pages/builds?per_page=5') or []): gh.pedir('POST', f'/repos/{REPO}/pages/builds')
    print('mudanças:', robo.mudou or 'nenhuma')
    if falhas: sys.exit(1)


if __name__ == '__main__': main()
