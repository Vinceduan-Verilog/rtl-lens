// One elastic register. A dequeue and an enqueue may coincide.
module byte_stage (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       in_valid,
    output logic       in_ready,
    input  logic [7:0] in_data,
    output logic       out_valid,
    input  logic       out_ready,
    output logic [7:0] out_data
);
    logic full_q;
    logic [7:0] data_q;

    assign in_ready  = !full_q || out_ready;
    assign out_valid = full_q;
    assign out_data  = data_q;

    // Track occupancy.
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            full_q <= 1'b0;
        else if (in_ready)
            full_q <= in_valid;
    end

    // Data is meaningful only when full.
    always_ff @(posedge clk) begin
        if (in_ready && in_valid)
            data_q <= in_data;
    end
endmodule
