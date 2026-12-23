#!/bin/bash
URL=https://127.0.0.1
echo "== 1. Редирект HTTP -> HTTPS =="
curl -s -o /dev/null -w "код %{http_code}, куда: %{redirect_url}\n" http://127.0.0.1/
echo "== 2. Без входа доступ закрыт =="
curl -sk -o /dev/null -w "код %{http_code}, куда: %{redirect_url}\n" $URL/
echo "== 3. Страница входа открывается =="
curl -sk -o /dev/null -w "код %{http_code}\n" $URL/login
echo "== 4. Регистрация работает =="
curl -sk -o /dev/null -w "код %{http_code}\n" --data-urlencode "username=${TEST_USERNAME:?Set TEST_USERNAME}" --data-urlencode "password=${TEST_PASSWORD:?Set TEST_PASSWORD}" $URL/register
echo "== 5. Сертификат действителен до =="
echo | openssl s_client -connect 127.0.0.1:443 2>/dev/null | openssl x509 -noout -enddate
echo "== 6. Порты 80 и 443 слушаются =="
ss -tln | grep -E ':(80|443) '
