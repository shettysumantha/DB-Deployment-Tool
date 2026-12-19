import unittest

from modules.db_compare.services.sql_generator import generate_function_sql


class SQLGeneratorTests(unittest.TestCase):
    def test_function_script_preserves_postgres_canonical_definition(self):
        definition = (
            "CREATE OR REPLACE FUNCTION public.example()\n"
            "RETURNS integer\n"
            "LANGUAGE sql\n"
            "IMMUTABLE\n"
            "SET search_path TO public\n"
            "AS $function$ SELECT 1; $function$;\n"
        )

        generated = generate_function_sql({"definition": definition})

        self.assertEqual(generated, definition)

    def test_function_script_adds_a_trailing_newline_to_canonical_definition(self):
        definition = "CREATE OR REPLACE FUNCTION public.example() RETURNS integer"

        generated = generate_function_sql({"definition": definition})

        self.assertEqual(generated, definition + "\n")
