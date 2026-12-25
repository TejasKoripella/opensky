"""Prices in a name or a task are found as before, and a long column of numbers does not stall the gate."""

import random
import re
import time
import unittest

from freefall.decide import local
from freefall.safety import gate

# The same pattern with digit runs that give characters back, as it was.
BACKTRACKING = re.compile(gate._PRICE.pattern.replace("*+", r"*\s*"), re.I)

PRICES = (
    "$4.99", " 4,99 € ", "4,99 €\n", "USD 20", "20 usd", "€9.99/month", "9.99 € / mo.", "$5 a month", "US$ 1,299.00",
    "1 299,00 €", "1.299,-€", "₹ 4 999", "5000 ¥", "5. dollars", "5 , euros", "$4\n5\n", "Transfer $50", "$50 , transfer",
    "50 € transfer", "send 12 7 45 , \t€", "Tip 5 dollars", "Bid $40", "Install for $2.99", "Get – 0,99 €", "for just 5 €",
)  # fmt: skip
NOT_PRICES = (
    "4.99", "12 7 45", "5usd", "5 usdt", "$", "$4.99 off", "4 € 5", "transfer 50", "$5\n. x\ntransfer", "send 5 , ",
    "send\n5 €", "for 5 apples", "page 5 of 20", "",
)  # fmt: skip


def seconds(pattern, text):
    best = 9e9
    for _ in range(3):
        start = time.process_time()
        assert not pattern.search(text)
        best = min(best, time.process_time() - start)
    return best


class NumberRuns(unittest.TestCase):
    def test_prices(self):
        for text in PRICES:
            self.assertEqual(gate.always_ask_category(text), "payment", text)
        for text in NOT_PRICES:
            self.assertEqual(gate.always_ask_category(text), "", text)

    def test_same_as_backtracking(self):
        rnd = random.Random(7)
        starts = ("", "", "send ", "transfer ", "for ", "get ", "x ", "$", "eur ")
        run = ("1", "20", "4.99", ",", ".", " ", "\n", "\t", "\xa0", "٣")
        ends = ("", "€", "$", "US$", "usd", "euros", "usdx", "/mo", "/", "per month", "a", "transfer", " transfer", "x")
        found = 0
        for _ in range(20000):
            text = "".join(
                rnd.choice(starts) + "".join(rnd.choices(run, k=rnd.randint(1, 6))) + rnd.choice(ends)
                for _ in range(rnd.randint(1, 2))
            )
            old, new = BACKTRACKING.search(text), gate._PRICE.search(text)
            self.assertEqual(old and old.span(), new and new.span(), repr(text))
            found += bool(new)
        self.assertGreater(found, 2000)

    def test_long_column(self):
        # Against the backtracking pattern on the same machine, not a time limit.
        for text in ("1" + " " * 1500 + "x", "12 7 45 103 9 " * 60 + "end", "$" + "12 7 45 103 9 " * 60 + "end"):
            self.assertLess(seconds(gate._PRICE, text) * 4, seconds(BACKTRACKING, text), text[:9])

    def test_equal_readings_come_once(self):
        self.assertEqual(local.readings("Expiry Date"), ["expiry date"])
        self.assertEqual(local.readings("SUBMİT"), ["submi̇t", "submit"])
        self.assertEqual(local.readings("Ѕend é"), ["ѕend é", "ѕend e", "send é", "send e"])
        self.assertTrue(local.risky("SUBMİT") and local.risky("Ѕend") and local.risky("send_button"))
        self.assertFalse(local.risky("Expiry Date"))
