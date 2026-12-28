// Independent teaching design. One accepted write and up to two prefix reads.
// FAULT=1 models advancing the head on a request that did not transfer.
module demo_ring #(parameter bit FAULT = 0) (
    input  logic clock_i, reset_ni, kill_i,
    input  logic write_i,
    input  logic [31:0] payload_i,
    input  logic permit_i,
    input  logic [1:0] want_i,
    output wire [1:0] offer_o,
    output wire [63:0] items_o,
    output wire take_first_o, take_next_o
);
    logic [31:0] mem [0:4];
    logic [2:0] head_q, tail_q, occupancy_q, peek_q;
    function automatic [2:0] wrap5(input integer x);
        wrap5 = (x >= 5) ? x - 5 : x;
    endfunction
    assign offer_o = {occupancy_q >= 2, occupancy_q != 0};
    assign take_first_o = permit_i && offer_o[0] && want_i[0];
    assign take_next_o  = take_first_o && offer_o[1] && want_i[1];
    assign items_o[31:0] = offer_o[0] ? mem[head_q] : 32'b0;
    assign items_o[63:32] = offer_o[1] ? mem[wrap5(head_q+1)] : 32'b0;
    wire [1:0] used = {1'b0,take_first_o} + {1'b0,take_next_o};
    wire [1:0] asked = {1'b0,want_i[0]} + {1'b0,want_i[1]};
    wire [1:0] advance = FAULT ? asked : used;
    wire push = write_i && (occupancy_q < 5);

    always_ff @(posedge clock_i) begin
        if (!reset_ni || kill_i) head_q <= 0;
        else head_q <= wrap5(head_q + advance);
    end
    always_ff @(posedge clock_i) begin
        if (!reset_ni || kill_i) tail_q <= 0;
        else if (push) tail_q <= wrap5(tail_q+1);
    end
    always_ff @(posedge clock_i) begin
        if (!reset_ni || kill_i) occupancy_q <= 0;
        else occupancy_q <= occupancy_q + push - used;
    end
    integer j;
    always_ff @(posedge clock_i) begin
        if (!reset_ni || kill_i)
            for (j=0; j<5; j=j+1) mem[j] <= 0;
        else if (push) mem[tail_q] <= payload_i;
    end
    // Speculative address may change on a blocked request. It owns no data.
    always_ff @(posedge clock_i) begin
        if (!reset_ni || kill_i) peek_q <= 0;
        else if (want_i[0]) peek_q <= wrap5(head_q + asked);
    end
endmodule
