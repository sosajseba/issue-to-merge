"""Tests of the demo app. They need the variables of an instance (DEMO_DB):
without them they are skipped, and skipping is not passing."""
import os
import unittest

import notes


@unittest.skipUnless(os.environ.get("DEMO_DB"), "DEMO_DB is not set")
class NotesTest(unittest.TestCase):
    def test_the_prepared_instance_has_its_welcome_note(self):
        instance = os.environ.get("DEMO_INSTANCE", "0")
        self.assertIn("welcome to instance %s" % instance, notes.all_notes())

    def test_a_note_is_added(self):
        notes.add("written by a test")
        self.assertEqual(notes.all_notes()[-1], "written by a test")


if __name__ == "__main__":
    unittest.main()
