# TikPost — vídeo, música e legenda

Aplicação web para links HTTPS públicos do TikTok. O frontend preserva o layout e as páginas informativas atuais do TikPost; a área privada do Instagram é integrada à mesma tela de resultado e usa a legenda que o TikPost AI acabou de gerar.

## Componentes

- FastAPI serve a versão do frontend em `index.html` e o endpoint `POST /api/gerar`.
- yt-dlp acessa somente vídeos públicos, sem cookies, login, proxy, CAPTCHA ou bypass de proteção.
- FFmpeg extrai até 12 segundos de áudio para reconhecimento com ShazamIO.
- Antes de disponibilizar a prévia, o vídeo é convertido para MP4/H.264/AAC e são removidos metadados comuns de contêiner/streams. Isso é higiene de privacidade de melhor esforço, **não uma garantia de remoção completa de todo identificador ou sinal**. A prévia mostrada e aprovada é o mesmo arquivo processado que o endpoint usa no envio.
- A publicação usa `instagrapi` (biblioteca não oficial, sem vínculo com a Meta) e o método `clip_upload` para criar Reel. O envio pode parar de funcionar se o Instagram mudar ou aplicar desafio/checkpoint; MFA/checkpoint não é automatizado.

A identificação online envia um trecho de áudio ao Shazam. Se ela falhar, o backend usa somente campos musicais específicos do TikTok, nunca a legenda/título do post ou o nome do criador.

## Limites

- Vídeos públicos somente; links privados, indisponíveis ou protegidos podem falhar.
- Limite de entrada e arquivo processado: 80 MB. Arquivos temporários expiram após uma hora.
- A área privada mantém credenciais e sessão `instagrapi` somente na memória do processo; sessões expiram após 30 minutos de inatividade. Use uma instância e um worker, sem escalar horizontalmente.
- O backend atual de produção e o frontend Cloudflare Pages ainda não foram atualizados com esta implementação. O teste público de `/api/instagram/config` do backend antigo retorna `404`; a área não foi habilitada nem publicada.

## Configuração privada fail-closed

Configure secrets somente no painel privado do host, nunca em arquivo, commit, HTML, logs ou mensagens. A área só habilita quando ambos os valores abaixo são válidos:

- `IG_AREA_PASSWORD`: senha forte e exclusiva da área privada.
- `IG_ALLOWED_ORIGIN`: origem HTTPS exata do frontend, sem caminho, barra final, query, curinga ou lista de origens (por exemplo, `https://tikpost.pages.dev`).

Não há username de Instagram pré-configurado. Depois de desbloquear a área, o proprietário informa o username e a senha da conta que deseja conectar. O servidor verifica o nome retornado pela conta autenticada; a conta confirmada fica vinculada à sessão e é mostrada com seu nome exato na prévia. O servidor verifica novamente a identidade antes de enviar.

A interface captura automaticamente a legenda do TikPost AI já gerada e pede cinco sugestões de hashtags ao backend. O texto final fica editável, mas nenhuma publicação acontece até a pessoa conferir o vídeo processado, a conta e a legenda exata, marcar a confirmação e clicar em publicar. A aprovação é única, expira em cinco minutos e vincula conta, legenda, nome do arquivo e SHA-256 do MP4 processado. O token de aprovação é consumido antes do envio para evitar repost automático em resultado ambíguo.

Para produção, atualize o frontend em Cloudflare Pages/Worker e o backend no Render com uma configuração de origem coerente; confirme que o projeto Render está em uma única instância e um worker; verifique a compilação e os endpoints `/health` e `/api/instagram/config`; só então coloque os secrets no painel privado. Não execute login real antes da configuração e revisão. Nenhuma credencial foi provisionada, e nenhum post real foi feito.

## Testes locais mock-only

```sh
python -m unittest -v test_instagram_private.py
```

Todos os testes usam clientes Instagram falsos. Um caso cria um MP4 com title/comment e creation_time, confirma que os metadados comuns foram removidos e verifica que os mesmos bytes processados são os que o cliente mock recebe após aprovação. Não há login ou envio real ao Instagram.

## Rodar com Docker

```sh
docker build -t tikpost .
docker run --rm -p 8080:8080 -v tikpost-media:/data/media tikpost
```

Acesse `http://localhost:8080`; o health check é `/health`.
