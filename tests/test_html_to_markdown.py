import sys
import os
import unittest
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '../src')))

from customs_assistant.app.utils.markdown_converter import convert_html_tables_to_markdown

class TestHtmlToMarkdown(unittest.TestCase):
    def test_simple_table(self):
        html = """
        <table>
            <tr>
                <th>Header 1</th>
                <th>Header 2</th>
            </tr>
            <tr>
                <td>Row 1 Col 1</td>
                <td>Row 1 Col 2</td>
            </tr>
        </table>
        """
        result = convert_html_tables_to_markdown(html)
        self.assertIn("| Header 1 | Header 2 |", result)
        self.assertIn("| --- | --- |", result)
        self.assertIn("| Row 1 Col 1 | Row 1 Col 2 |", result)

    def test_ragged_table(self):
        # Header has 1 col, body has 2 cols
        html = """
        <table>
            <tr><th>Header 1</th></tr>
            <tr><td>Row 1 Col 1</td><td>Row 1 Col 2</td></tr>
        </table>
        """
        result = convert_html_tables_to_markdown(html)
        # Should contain both columns
        self.assertIn("| Row 1 Col 1 | Row 1 Col 2 |", result)
        # Header should be padded
        self.assertIn("| Header 1 |  |", result)

    def test_pipe_in_cell(self):
        html = """
        <table><tr><td>Value with | pipe</td></tr></table>
        """
        result = convert_html_tables_to_markdown(html)
        # Pipe should be escaped
        self.assertIn(r"Value with \| pipe", result)

    def test_multiple_tables(self):
        html = """
        T1: <table><tr><td>1</td></tr></table>
        T2: <table><tr><td>2</td></tr></table>
        """
        result = convert_html_tables_to_markdown(html)
        self.assertIn("| 1 |", result)
        self.assertIn("| 2 |", result)

if __name__ == '__main__':
    unittest.main()
