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
