# TikTok: vídeo e música

Aplicação web simples para um link HTTPS público do TikTok: baixa o vídeo e tenta identificar a música online com ShazamIO.

## Componentes

- FastAPI serve a interface e `POST /api/gerar`.
- yt-dlp acessa somente vídeos públicos, sem cookies, login, proxy, CAPTCHA ou bypass de proteção.
- FFmpeg extrai até 12 segundos de áudio para reconhecimento com ShazamIO.
- Não usa serviços de identificação pagos, chaves de API nem catálogo musical local.

A identificação online envia uma impressão/trecho de áudio ao serviço Shazam. O reconhecimento pode falhar ou retornar uma correspondência incorreta. Se ShazamIO não identificar, o backend só utiliza os campos musicais específicos expostos pelo TikTok, nunca a legenda/título do post ou o nome do criador.

## Limites

- Vídeos públicos somente; links privados, indisponíveis ou protegidos podem falhar.
- Limite de download: 80 MB. Os arquivos temporários são removidos após uma hora.
- `MEDIA_DIR` pode apontar para armazenamento persistente se o host suportar; sem isso, arquivos temporários podem se perder ao reiniciar o serviço.
- ShazamIO é uma biblioteca não oficial, sem SLA; o serviço ou o TikTok pode mudar ou limitar o acesso.

## Rodar com Docker

```sh
docker build -t tiktok-legenda .
docker run --rm -p 8080:8080 -v tiktok-media:/data/media tiktok-legenda
```

Acesse `http://localhost:8080`. Para verificar o serviço: `/health`.


## Instagram privado (feature branch; ainda não implantado)

Esta alteração adiciona uma área de publicação manual para uma conta de criador configurada. Ela usa a biblioteca não oficial `instagrapi` e pode parar de funcionar se o Instagram mudar ou impor verificação; não é uma integração oficial da Meta. Não use se não aceitar esse risco. Desafios de MFA/checkpoint não são automatizados.

**Fail-closed:** a API retorna indisponível e não aceita login se faltar qualquer variável de ambiente abaixo. Configure-as somente no painel privado do host (Render), nunca em arquivos, commits, logs, HTML ou mensagens:

- `IG_AREA_PASSWORD`: senha forte, exclusiva, provisionada pelo proprietário no secret manager do host. Nenhuma senha foi fornecida ou embutida.
- `IG_EXPECTED_USERNAME`: nome público exato da conta de criador autorizada.
- `IG_ALLOWED_ORIGIN`: origem HTTPS exata do frontend (por exemplo `https://tikpost.pages.dev`); sem caminho, barra ou curinga. Confirme o domínio real antes de habilitar.

O navegador envia a senha da área e, depois, as credenciais do Instagram por HTTPS ao backend; elas não são gravadas em disco. O objeto de sessão `instagrapi`, tokens de área e desafio CSRF ficam apenas na memória do processo e desaparecem ao reiniciar. Sessões expiram após 30 minutos de inatividade. Mantenha **uma única instância e um worker**; não há armazenamento compartilhado. O limite em memória restringe cada rota sensível a oito tentativas por IP em 15 minutos e reinicia junto com o processo.

Cada fluxo pede um vídeo temporário já gerado, prepara uma prévia que fixa o hash do arquivo, legenda e conta confirmada, e expira em cinco minutos. O upload só começa após o botão de confirmação explícita. Cada aprovação é consumida atomicamente antes do envio; se o resultado for ambíguo, a interface orienta a conferir o perfil antes de tentar outra vez. As cinco hashtags são sugestões heurísticas derivadas do texto ou genéricas; não são fatos nem são inseridas automaticamente.

O workflow desta branch **não foi implantado**. Antes de habilitar, confira a origem e o domínio HTTPS, revise a política e os riscos do Instagram/instagrapi, mantenha o serviço em uma instância, configure os secrets diretamente no Render, atualize o frontend hospedado no Cloudflare Pages para incluir esta versão e confira que a API aceita apenas a origem esperada. Não execute um login real até concluir essa configuração e revisão.

Testes locais: `python -m unittest -v test_instagram_private.py` (mocks; não acessa o Instagram nem faz publicação).
