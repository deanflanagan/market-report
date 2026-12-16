import argparse
import unittest

from option_quote_collector import parse_symbol_list


class OptionSymbolTests(unittest.TestCase):
    def test_symbol_list_is_normalized_and_deduplicated(self):
        self.assertEqual(parse_symbol_list("nke, FCX, NKE"), ("NKE", "FCX"))

    def test_symbol_list_rejects_empty_or_invalid_values(self):
        for value in (" , ", "NKE;rm"):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    parse_symbol_list(value)


if __name__ == "__main__":
    unittest.main()
