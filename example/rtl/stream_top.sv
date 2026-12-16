// Two stages share a module definition but have independent state.
module stream_top (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       in_valid,
    output logic       in_ready,
    input  logic [7:0] in_data,
    output logic       out_valid,
    input  logic       out_ready,
    output logic [7:0] out_data
);
    logic mid_valid, mid_ready;
    logic [7:0] mid_data;

    byte_stage u_first (
        .clk(clk), .rst_n(rst_n),
        .in_valid(in_valid), .in_ready(in_ready), .in_data(in_data),
        .out_valid(mid_valid), .out_ready(mid_ready), .out_data(mid_data)
    );

    byte_stage u_second (
        .clk(clk), .rst_n(rst_n),
        .in_valid(mid_valid), .in_ready(mid_ready), .in_data(mid_data),
        .out_valid(out_valid), .out_ready(out_ready), .out_data(out_data)
    );
endmodule
