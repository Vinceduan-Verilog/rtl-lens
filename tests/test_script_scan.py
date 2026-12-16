"""Run from the rtl-lens directory with python -B -m unittest discover -s tests."""

import unittest

from script_scan import extract


class ScriptScanTests(unittest.TestCase):
    def scan(self, source, lang):
        rows = list(extract(source, lang))
        for row in rows:
            self.assertEqual(len(row), 7)
            self.assertTrue(all(isinstance(value, str) for value in row[:5]))
            self.assertTrue(1 <= row[5] <= row[6] <= len(source.splitlines()))
        return [r[:4] + r[5:] for r in rows]

    def test_ruby(self):
        src = """module Build
  class RTL
    require_relative '../lib/generate'
    def self.run(name)
      File.open(File.join(out, "#{name}.sv"), "w") do |fh|
        fh.puts "defs.svh" # omit.svh
      end
      File.write('out/list.f', File.read("src/list.f.erb"))
    end
  end
end
load("helpers.rb")
"""
        hits = self.scan(src, "ruby")
        self.assertIn(("script_def", "Build::RTL", "run", "def", 4, 9), hits)
        self.assertIn(("script_def", "Build", "RTL", "class", 2, 10), hits)
        self.assertIn(("script_def", "", "Build", "module", 1, 11), hits)
        self.assertIn(
            ("script_dep", "Build::RTL", "../lib/generate", "require_relative", 3, 3), hits
        )
        self.assertIn(("script_dep", "", "helpers.rb", "load", 12, 12), hits)
        self.assertIn(("script_file", "Build::RTL", "#{name}.sv", "write", 5, 5), hits)
        self.assertIn(("script_file", "Build::RTL", "defs.svh", "mention", 6, 6), hits)
        self.assertIn(("script_file", "Build::RTL", "list.f.erb", "read", 8, 8), hits)
        self.assertIn(("script_file", "Build::RTL", "list.f", "write", 8, 8), hits)
        self.assertNotIn("omit.svh", [r[2] for r in hits])

    def test_perl(self):
        src = """package Design::Lists;
use File::Spec;
require "etc/common.pm";
sub build
{
  open my $out, '>>', "${dir}/compile.flist" or die;
  open(IN, "<base.f") or die;
  print $out "$root/hw.v $src/lib.vh";
}
"""
        rows = self.scan(src, "perl")
        self.assertIn(("script_def", "", "Design::Lists", "package", 1, 1), rows)
        self.assertIn(("script_def", "Design::Lists", "build", "sub", 4, 9), rows)
        self.assertIn(("script_dep", "Design::Lists", "File::Spec", "use", 2, 2), rows)
        self.assertIn(("script_dep", "Design::Lists", "etc/common.pm", "require", 3, 3), rows)
        self.assertIn(("script_file", "Design::Lists", "compile.flist", "write", 6, 6), rows)
        self.assertIn(("script_file", "Design::Lists", "base.f", "read", 7, 7), rows)
        self.assertIn(("script_file", "Design::Lists", "hw.v", "mention", 8, 8), rows)
        self.assertIn(("script_file", "Design::Lists", "lib.vh", "mention", 8, 8), rows)
        self.assertTrue(any("${dir}/compile.flist" in r[4] for r in extract(src, "perl")))

    def test_strings_and_doc_comments(self):
        self.assertFalse(self.scan("# fake.pl\n=pod\nuse Foo;\n=cut\n__END__\nf.v", "perl"))
        self.assertFalse(self.scan('=begin\nclass Foo\n=end\n"require foo"\n', "ruby"))
        rows = self.scan("x = <<~EOS\nclass Dummy\nuse Lib\n-f src.f\nEOS\n", "ruby")
        self.assertEqual(rows, [("script_file", "", "src.f", "mention", 4, 4)])

    def test_unknown_variables_and_whitespace(self):
        rows = self.scan('open my $fh, ">", $path;\n', "perl")
        self.assertEqual(rows, [("script_file", "", "$path", "write", 1, 1)])
        rows = self.scan('open("a dir/my file.sv", "w")\r\nFile.read("manifest")', "ruby")
        self.assertEqual(
            rows,
            [
                ("script_file", "", "my file.sv", "write", 1, 1),
                ("script_file", "", "manifest", "read", 2, 2),
            ],
        )

    def test_multiline_ruby_generator(self):
        src = """module Gen
  require_relative(
    '../lib/manifest'
  )
  def emit(name)
    File.write(
      File.join(ROOT, name + ".sv"),
      File.read(
        "templates/fifo.sv.erb"
      )
    )
    File.open(
      "out/" + "defs.svh",
      "w"
    ) do |out|
      out.puts "foo.vh"
    end
    system("perl", "scripts/make.pl", "-f", "design.f")
  end
end
"""
        rows = self.scan(src, "ruby")
        self.assertIn(("script_dep", "Gen", "../lib/manifest", "require_relative", 2, 4), rows)
        self.assertIn(("script_file", "Gen", "{name}.sv", "write", 6, 11), rows)
        self.assertIn(("script_file", "Gen", "fifo.sv.erb", "read", 6, 11), rows)
        self.assertIn(("script_file", "Gen", "defs.svh", "write", 12, 15), rows)
        self.assertIn(("script_call", "Gen", "make.pl", "system", 18, 18), rows)
        self.assertIn(("script_def", "Gen", "emit", "def", 5, 19), rows)
        self.assertNotIn(".sv", [r[2] for r in rows])

    def test_multiline_perl_generator(self):
        src = """package RTL::Lists;
require
   "make.pm";
open(
    my $fh,
    ">",
    $dir . "/rtl.f"
) or die;
open my $in,
    '<',
    "sources.flist";
system('ruby', 'gen.rb', 'foo.yaml');
"""
        rows = self.scan(src, "perl")
        self.assertIn(("script_dep", "RTL::Lists", "make.pm", "require", 2, 3), rows)
        self.assertIn(("script_file", "RTL::Lists", "rtl.f", "write", 4, 8), rows)
        self.assertIn(("script_file", "RTL::Lists", "sources.flist", "read", 9, 11), rows)
        self.assertIn(("script_call", "RTL::Lists", "gen.rb", "system", 12, 12), rows)

    def test_dynamic_construction_is_only_a_hint(self):
        src = r"""my $out = $root . "/rtl/" . $base . "_dma.sv";
open my $fh, ">", $out;
system('cat', 'lib/gen.pl');
"""
        rows = list(extract(src, "perl"))
        self.assertEqual(
            [(r[2], r[3]) for r in rows],
            [("{$base}_dma.sv", "mention"), ("$out", "write"), ("gen.pl", "mention")],
        )
        self.assertTrue(rows[0][4].startswith("dynamic | "))
        self.assertTrue(rows[1][4].startswith("dynamic | "))
        ruby = """require_relative File.join(__dir__, 'cfg')
exec "ruby gen.rb"
# system("perl hidden.pl")
spawn("perl","lib/run.pl")
"""
        found = list(extract(ruby, "ruby"))
        self.assertIn(("script_dep", "{__dir__}/cfg"), [(r[0], r[2]) for r in found])
        calls = [r for r in found if r[0] == "script_call"]
        self.assertEqual([(r[2], r[3]) for r in calls], [("gen.rb", "exec"), ("run.pl", "spawn")])
        self.assertTrue(all(r[4].startswith("possible | ") for r in calls))

    def test_long_generated_input_and_unclosed_call(self):
        rows = self.scan('File.write("top.sv", "payload");' * 2000, "ruby")
        self.assertEqual(len(rows), 2000)
        self.assertTrue(all(r[3] == "write" for r in rows))
        self.assertEqual(self.scan("open " * 5000, "ruby"), [])
        long_payload = "ZZ" * 40000 + " foo.vh"
        self.assertEqual(
            self.scan(long_payload, "perl"), [("script_file", "", "foo.vh", "mention", 1, 1)]
        )
        # An unfinished call cannot swallow declarations far below it.
        src = "File.write(\n" + "x\n" * 30 + "def ok\nend\n"
        self.assertIn(("script_def", "", "ok", "def", 32, 33), self.scan(src, "ruby"))


if __name__ == "__main__":
    unittest.main()
