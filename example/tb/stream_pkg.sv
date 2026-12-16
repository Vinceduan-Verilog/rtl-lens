// Source navigation example only. The testbench provides UVM macros and sampling.
package stream_pkg;
    import uvm_pkg::*;

    class byte_monitor extends uvm_monitor;
        `uvm_component_utils(byte_monitor)
        uvm_analysis_port #(byte unsigned) ap;
        int unsigned channel_id;

        function new(string name, uvm_component parent);
            super.new(name, parent);
            ap = new("ap", this);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            if (!uvm_config_db#(int unsigned)::get(this, "", "channel_id", channel_id))
                `uvm_fatal("CFG", "Missing channel_id")
        endfunction

        // Called by the sampler for each accepted transfer.
        function void observe(byte unsigned data);
            ap.write(data);
        endfunction
    endclass

    class byte_scoreboard extends uvm_scoreboard;
        `uvm_component_utils(byte_scoreboard)
        uvm_analysis_imp #(byte unsigned, byte_scoreboard) observed;
        int unsigned received;

        function new(string name, uvm_component parent);
            super.new(name, parent);
            observed = new("observed", this);
        endfunction

        function void write(byte unsigned data);
            received++;
        endfunction
    endclass

    class stream_env extends uvm_env;
        `uvm_component_utils(stream_env)
        byte_monitor mon;
        byte_scoreboard sb;

        function new(string name, uvm_component parent);
            super.new(name, parent);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            uvm_config_db#(int unsigned)::set(this, "mon", "channel_id", 3);
            mon = byte_monitor::type_id::create("mon", this);
            sb = byte_scoreboard::type_id::create("sb", this);
        endfunction

        function void connect_phase(uvm_phase phase);
            super.connect_phase(phase);
            mon.ap.connect(sb.observed);
        endfunction
    endclass
endpackage
