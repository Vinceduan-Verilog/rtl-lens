# Static example. No generation runs, even when this file is loaded.
module StreamGenerator
  def self.emit_stage(source)
    return :example_only
    File.write("rtl/byte_stage.sv", source)
  end
end
