# Реальные стандарты и API для разделов, которых нет в данных Vadarod

Исследование от 01.12.2026. [V] — проверено на странице, [I] — вывод. Подключать реальные банки по ТЗ нельзя;
это ориентиры, по которым можно расширить mock и сослаться в питче.

## 1. Поступления (выручка, ЕРИП, эквайринг)
- **СПР 6.02-1-2022 «Открытые банковские API. Платёжные API»** (Постановление Правления НБРБ № 314 от 26.08.2022) [V]:
  `GET /accounts`, `GET /accounts/{accountId}/balances`, `POST /statements/{accountId}`,
  `POST /accounts/{accountId}/transactions` → `GET /accounts/{accountId}/transactions/{transactionListId}`, `/accountConsents`.
  Поля транзакции: transactionId, **creditDebitIndicator**, status, bookingDateTime, valueDate, amount, currency,
  transactionDetails, debtor/debtorAccount, creditor/creditorAccount, merchantDetails [V]. Приорбанк работает по стандарту [V].
- ЕРИП/эквайринг: вебхук bePaid — `transaction{status, uid, amount, currency, paid_at, payment_method_type, erip{service_no, account_number, agent_name}}` [V].
- **Предлагаемый mock** [I]: `GET /open-banking/v1.0/accounts/{accountId}/transactions?fromBookingDateTime&toBookingDateTime&creditDebitIndicator=Credit`
  → transactionId, creditDebitIndicator, bookingDateTime, amount, currency, debtor.name, debtorAccount, transactionDetails, channel (ERIP|ACQUIRING|TRANSFER — наше поле).

## 2. Касса и инкассация
- Публичного белорусского стандарта не найдено [I]. Ориентир — **Sber API (РФ)**: `POST /v1/encashments/waybill`,
  `GET /v1/encashments/waybill/{externalId}/state`, `GET /v1/encashments/object` [V].
- Mock [I]: `POST /v1/encashments/waybill` — externalId, objectId, date, accountId, amount, bagNumber, status (CREATED|ACCEPTED|CREDITED).

## 3. Валютные операции
- Альфа-Банк Беларусь, API «Обмен валют» (partner.fx): котировки, заявки покупка/продажа/конверсия, история [V], пути закрыты.
- Подробная спецификация — **Sber Business API (РФ)**: `POST /v1/curr-sell`, `/v1/curr-buy`, `/v1/orders-mandatory-sale`,
  `/v1/bank-control-statements/reg-curr-contracts` [V]. Поля CurrSell: externalId, debitAmount, creditAmount, course,
  payerAccount, payeeAccount, valueDate; в ответе factRate, bankStatus [V].
- Mock [I]: `POST /v1/currency/sell|buy|convert` с той же подписью OTP_SMS, что у PAYDOCBY.

В питче: «поступления — по стандарту НБРБ СПР 6.02-1-2022», для кассы и валюты — «по образцу Sber Business API».
Не утверждать, что так делает Сбер Банк Беларусь (не проверено).

## Источники
- https://etalonline.by/document/?regnum=b22238836p — СПР 6.02-1-2022
- https://www.mtbank.by/business/services/open-api/ — МТБанк, выписка (документация по договору)
- https://developerhub.alfabank.by/developerhub/site/pages/item-info.jag?name=partner.fx&provider=admin — Альфа, обмен валют
- https://docs.bepaid.by/en/payment_methods/apms/erip/webhooks/ — bePaid ЕРИП вебхуки
- https://developers.sber.ru/docs/ru/sber-api/scenarios/encashment/overview — Sber API инкассация
- https://sberbusinessapi-documentation.github.io/ — Sber Business API (выписка, валюта, валютный контроль)
