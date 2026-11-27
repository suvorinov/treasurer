import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Tuple

import ccxt.async_support as ccxt

# Настройка логирования (вывод в консоль с временем и уровнем)
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

class SpreadMonitor:
    """
    Мониторинг арбитражных спредов между криптовалютными биржами.

    Attributes:
        exchanges (List[str]): Список названий бирж для мониторинга (должны совпадать с именами в ccxt).
        symbol (str): Торговая пара для мониторинга (например, 'USDT/RUB' или 'BTC/USDT').
        threshold (float): Минимальный процент спреда для срабатывания алерта.
        fee_rate (float): Оценка суммарной комиссии (ввод/вывод + торговая), например, 0.005 (0.5%).
    """

    def __init__(self, exchanges: List[str], symbol: str, threshold: float, fee_rate: float = 0.005):
        self.exchanges = exchanges
        self.symbol = symbol
        self.threshold = threshold
        self.fee_rate = fee_rate

    async def fetch_price(self, exchange_name: str) -> Tuple[str, float]:
        """
        Получает текущую цену тикера с указанной биржи.

        Args:
            exchange_name (str): Название биржи (например, 'bybit', 'htx').

        Returns:
            Tuple[str, float]: Кортеж из названия биржи и последней цены (last price).
        """
        # Инициализация экземпляра биржи из ccxt
        exchange_class = getattr(ccxt, exchange_name)
        exchange = exchange_class()
        
        try:
            # Запрос тикера
            ticker = await exchange.fetch_ticker(self.symbol)
            price = ticker.get('last')
            if price is None:
                logging.warning(f"Цена для {self.symbol} на {exchange_name} не найдена.")
                return exchange_name, 0.0
            return exchange_name, float(price)
        except ccxt.NetworkError as e:
            logging.error(f"Сетевая ошибка на {exchange_name}: {e}")
            return exchange_name, 0.0
        except ccxt.ExchangeError as e:
            logging.error(f"Ошибка биржи {exchange_name}: {e}")
            return exchange_name, 0.0
        finally:
            # Обязательное закрытие сессии для освобождения ресурсов
            await exchange.close()

    async def monitor_loop(self, interval: int = 10):
        """
        Основной цикл мониторинга.

        Args:
            interval (int): Пауза между итерациями опроса в секундах.
        """
        logging.info(f"Запуск мониторинга пары {self.symbol} на биржах: {', '.join(self.exchanges)}")
        logging.info(f"Порог срабатывания: {self.threshold * 100}%, Учет комиссий: {self.fee_rate * 100}%")

        while True:
            try:
                # Асинхронный сбор данных со всех бирж одновременно
                tasks = [self.fetch_price(ex) for ex in self.exchanges]
                results = await asyncio.gather(*tasks)

                # Фильтрация нулевых цен (ошибок)
                valid_prices = {ex: price for ex, price in results if price > 0}

                if len(valid_prices) < 2:
                    logging.warning("Недостаточно данных для расчета спреда. Пропуск итерации.")
                    await asyncio.sleep(interval)
                    continue

                # Поиск максимальной и минимальной цены
                max_ex, max_price = max(valid_prices.items(), key=lambda x: x[1])
                min_ex, min_price = min(valid_prices.items(), key=lambda x: x[1])

                # Расчет чистого спреда: ((Макс - Мин) / Мин) - Комиссии
                raw_spread = (max_price - min_price) / min_price
                net_spread = raw_spread - (self.fee_rate * 2) # *2 т.к. комиссия берется дважды (покупка + продажа)

                if net_spread >= self.threshold:
                    self._trigger_alert(max_ex, min_ex, max_price, min_price, net_spread)
                else:
                    # Тихий лог для отладки (можно убрать или сделать DEBUG)
                    logging.debug(f"Спред: {net_spread * 100:.2f}% | Макс: {max_price} ({max_ex}) | Мин: {min_price} ({min_ex})")

            except Exception as e:
                logging.error(f"Непредвиденная ошибка в цикле мониторинга: {e}")

            await asyncio.sleep(interval)

    def _trigger_alert(self, max_ex: str, min_ex: str, max_price: float, min_price: float, net_spread: float):
        """
        Формирует и выводит алерт о найденной арбитражной возможности.
        В будущем здесь можно добавить отправку в Telegram или Webhook на твой сервер.
        """
        alert_msg = (
            f"\n🚨 АЛЕРТ: Обнаружен выгодный спред! 🚨\n"
            f"Время: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Пара: {self.symbol}\n"
            f"Покупка на: {min_ex} по цене {min_price}\n"
            f"Продажа на: {max_ex} по цене {max_price}\n"
            f"Чистый спред (после комиссий): {net_spread * 100:.2f}%\n"
            f"----------------------------------------"
        )
        logging.warning(alert_msg)
        # TODO: Добавить отправку alert_msg через requests.post в твой Telegram-бот или локальный API

async def main():
    """
    Точка входа в приложение.
    """
    # Конфигурация: отслеживаем USDT/RUB на Bybit и HTX (или других, поддерживающих эту пару)
    # Если пара USDT/RUB недоступна, можно использовать 'BTC/USDT' для межбиржевого арбитража
    monitor = SpreadMonitor(
        exchanges=['bybit', 'htx', 'gateio'], 
        symbol='USDT/RUB', 
        threshold=0.01,  # 1% чистого спреда
        fee_rate=0.002   # 0.2% на операцию (агрессивная оценка для P2P/спота)
    )
    
    try:
        await monitor.monitor_loop(interval=15)
    except KeyboardInterrupt:
        logging.info("Мониторинг остановлен пользователем.")

if __name__ == "__main__":
    # Запуск асинхронного цикла событий
    asyncio.run(main())
    
